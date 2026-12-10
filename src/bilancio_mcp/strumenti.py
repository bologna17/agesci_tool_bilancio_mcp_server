'''
Strumenti MCP esposti all'assistente. Ogni strumento lavora sulla sessione dell'utente che fa
la richiesta, con i permessi del suo incarico su Tool Bilancio.
'''
import datetime
import logging
import time
from typing import Any, Callable, Literal, Optional, TypeVar

import anyio
from pydantic import BaseModel, Field
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from agesci_tool_bilancio_pyhelper import (
    INVARIATO,
    ROME,
    DettagliVoce,
    ContoCassa,
    Giroconto,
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

from . import importazione
from .sessioni import Sessione, SessioneScaduta

logger = logging.getLogger(__name__)

T = TypeVar('T')

ISTRUZIONI = '''\
Questo server permette di leggere e gestire su AGESCI Tool Bilancio le voci di prima nota, le
categorie, i conti e i giroconti, con le credenziali e i permessi dell'utente collegato.

- Si lavora sempre con un incarico (es. tesoriere di gruppo o di zona) e un anno di esercizio
  (dal 1 ottobre al 30 settembre). Se l'utente ha più incarichi, verifica con elenca_incarichi
  quale è attivo e chiedi all'utente quale usare in caso di dubbio.
- Gli importi sono in euro. Le date sono nel formato AAAA-MM-GG.
- Usa sempre gli id restituiti dagli strumenti di elenco (conti, tipi, categorie, voci,
  giroconti): non inventarli.
- Ogni scrittura finisce nel bilancio reale. Prima di scrivere riepiloga all'utente cosa farai e
  chiedi conferma esplicita. Per più inserimenti o modifiche insieme (per esempio da un estratto
  conto) basta mostrare la tabella completa delle operazioni e chiedere una sola conferma per
  tutta la tabella. Le eliminazioni (di voci, categorie, conti, giroconti) vanno mostrate e
  confermate una per una. Modifiche ed eliminazioni non si possono annullare.
- Per importare un estratto conto (CSV o PDF della banca letto da te): individua data, importo
  con segno e causale di ogni riga, chiama analizza_movimenti, salta le righe già presenti,
  prepara per le altre una descrizione chiara e tipo, categoria o giroconto (seguendo i
  suggerimenti, ma chiedi all'utente quando sono incerti o mancano), poi inserisci_voci con
  solo_verifica=true, mostra la tabella e, dopo la conferma, inserisci_voci senza verifica.
  Per correggere molte voci insieme usa modifica_voci nello stesso modo.
- Prima di modificare o eliminare una voce trovala con cerca_voci e mostrala all'utente; per la
  modifica indica cosa cambia.
- Uno spostamento di soldi tra due conti dello stesso incarico (per esempio un prelievo dalla
  banca alla cassa, o soldi messi da parte in un conto dedicato) è un giroconto, non un'entrata
  più un'uscita: usa crea_giroconto. Le due voci che Tool Bilancio crea per ogni giroconto si
  cambiano solo tramite il giroconto.
- I conti possono servire anche come "salvadanai" per soldi destinati a uno scopo (per esempio
  "Tende reparto"), alimentati con giroconti. Ricorda all'utente che compaiono come conti nel
  rendiconto e che il numero di conti aperti è limitato.
- Le voci consolidate, i saldi iniziali e i movimenti delle raccolte fondi occasionali (voci
  con il campo raccolta_fondi) compaiono negli elenchi e contano nei saldi, ma non si
  modificano né si eliminano da qui: per quelli, e per registrare nuove raccolte fondi, usare
  l'app web https://bilancio.agesci.it/.
'''

LETTURA = ToolAnnotations(read_only_hint=True, open_world_hint=True)
SCELTA = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
SCRITTURA = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False,
                            open_world_hint=True)
DISTRUTTIVA = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True,
                              open_world_hint=True)

MAX_VOCI = 200
MAX_MOVIMENTI = 300
MAX_SCRITTURE = 100
PAUSA_SCRITTURE = 0.5
'''Secondi tra una scrittura e l'altra nelle operazioni in blocco, per non caricare il servizio'''


class MovimentoEstratto(BaseModel):
    '''Una riga dell'estratto conto'''
    data: str = Field(description="Data dell'operazione, AAAA-MM-GG")
    importo: float = Field(description='In euro, con segno: positivo entrata, negativo uscita')
    causale: str = Field(description='Causale o descrizione della banca, completa')


class NuovaVoce(BaseModel):
    '''Una voce da inserire, oppure un giroconto se è indicato giroconto_con_conto_id'''
    conto_id: int
    data: str = Field(description='AAAA-MM-GG, dentro l\'anno attivo')
    descrizione: str = Field(description='Breve e chiara, come la scriverebbe un tesoriere (non la causale bancaria)')
    importo: float = Field(description='In euro, maggiore di zero')
    verso: Literal['entrata', 'uscita']
    tipo_id: Optional[int] = Field(None, description='Da elenca_tipi_entrata_uscita, dello stesso verso')
    categoria_id: Optional[int] = None
    giroconto_con_conto_id: Optional[int] = Field(
        None, description='Per un giroconto al posto del tipo: l\'altro conto. Con verso uscita i soldi '
        'vanno da conto_id a questo conto, con verso entrata arrivano da questo conto a conto_id')


class ModificaVoce(BaseModel):
    '''Modifica di una voce esistente: cambiano solo i campi indicati'''
    voce_id: int
    descrizione: Optional[str] = None
    data: Optional[str] = None
    importo: Optional[float] = None
    verso: Optional[Literal['entrata', 'uscita']] = None
    tipo_id: Optional[int] = None
    conto_id: Optional[int] = None
    categoria_id: Optional[int] = None
    togli_categoria: bool = False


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
        **({'raccolta_fondi': {'id': v.id_raccolta_fondi, 'nome': v.denominazione_evento_rf or v.descrizione_rf}}
           if v.is_movimento_raccolta_fondi else {}),
    }


def _conto(c: ContoCassa) -> dict[str, Any]:
    return {
        'id': c.id,
        'nome': c.label,
        'descrizione': c.descrizione,
        'tipo': c.tipoconto_str,
        'tipo_id': c.idtipoconto,
        'unita': c.nomeUnita or c.codiceUnita or None,
        'attivo_dal': c.data_inizio_attivita.date().isoformat() if c.data_inizio_attivita else None,
        'chiuso_dal': c.data_fine_attivita.date().isoformat() if c.data_fine_attivita else None,
        'chiuso': bool(c.nolongeractive),
    }


def _giroconto(g: Giroconto) -> dict[str, Any]:
    return {
        'id': g.id,
        'data': g.data.astimezone(ROME).date().isoformat() if g.data else None,
        'importo': round(g.importo, 2),
        'da_conto': {'id': g.da_conto_id, 'nome': g.da_conto},
        'a_conto': {'id': g.a_conto_id, 'nome': g.a_conto},
        'note': g.note,
        'voci_collegate': [g.da_voce_id, g.a_voce_id],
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
    async def elenca_conti(anche_chiusi: bool = False) -> dict[str, Any]:
        '''Elenca i conti (banche, casse, carte, salvadanai...) dell'incarico e dell'anno attivi.
        Con anche_chiusi=true comprende i conti chiusi. Indica anche i tipi di conto disponibili
        e quanti conti aperti si possono ancora creare.'''
        def lavoro(s: Sessione):
            client = s.client()
            conti = client.list_conti_tutti() if anche_chiusi else client.conti
            limite = client._limite_conti()
            aperti = len(client.conti)
            return {
                **_stato(client),
                'conti': [_conto(c) for c in conti],
                'tipi_conto': [{'id': k, 'nome': v} for k, v in sorted((client.tipi_conto or {}).items())],
                'massimo_conti_aperti': limite,
                'conti_aperti': aperti,
            }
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

    # --- Saldi, categorie, conti e giroconti

    @server.tool(annotations=LETTURA)
    async def saldi_conti(data_a: Optional[str] = None) -> dict[str, Any]:
        '''Saldo di ogni conto attivo nell'anno attivo, fino alla data indicata (AAAA-MM-GG,
        compresa) o a oggi, calcolato come nella pagina dei conti dell'app web: saldo iniziale
        dell'anno più entrate meno uscite, compresi giroconti e movimenti delle raccolte fondi.
        Per ogni conto indica anche saldo iniziale, entrate e uscite. Utile per i conti usati come
        salvadanai e per confrontare la banca con l'estratto conto.'''
        fino_a = _data(data_a, 'data_a')

        def lavoro(s: Sessione):
            client = s.client()
            voci = client.list_voci(data_a=fino_a, includi_saldi_calcolati=True)
            parti = {c.id: {'iniziale': 0.0, 'entrate': 0.0, 'uscite': 0.0} for c in client.conti}
            for v in voci:
                if v.conto is None or v.conto.id not in parti:
                    continue
                p = parti[v.conto.id]
                if v.is_saldo_calcolato or v.is_saldoiniziale or v.is_saldoiniziale_manuale:
                    p['iniziale'] += v.importo
                elif v.importo > 0:
                    p['entrate'] += v.importo
                else:
                    p['uscite'] -= v.importo
            conti = []
            for c in client.conti:
                p = parti[c.id]
                conti.append({
                    'id': c.id, 'nome': c.label, 'tipo': c.tipoconto_str,
                    'saldo_iniziale': round(p['iniziale'], 2), 'entrate': round(p['entrate'], 2),
                    'uscite': round(p['uscite'], 2), 'saldo': round(p['iniziale'] + p['entrate'] - p['uscite'], 2),
                })
            return {**_stato(client), 'fino_al': (fino_a or datetime.date.today()).isoformat(), 'conti': conti,
                    'totale_saldi_iniziali': round(sum(c['saldo_iniziale'] for c in conti), 2),
                    'totale': round(sum(c['saldo'] for c in conti), 2)}
        return await esegui(lavoro)

    @server.tool(annotations=SCRITTURA)
    async def crea_categoria(nome: str) -> dict[str, Any]:
        '''Crea una categoria (etichetta per raggruppare le voci, per esempio un campo o un
        progetto) nell'incarico attivo. Chiedi prima conferma all'utente.'''
        def lavoro(s: Sessione):
            categoria = s.client().save_categoria(nome)
            logger.info('Creata categoria %s da socio %s', categoria.id, s.codice_socio)
            return {'messaggio': 'Categoria creata', 'categoria': {'id': categoria.id, 'nome': categoria.label}}
        return await esegui(lavoro)

    @server.tool(annotations=DISTRUTTIVA)
    async def rinomina_categoria(categoria_id: int, nome: str) -> dict[str, Any]:
        '''Rinomina una categoria (id da elenca_categorie). Le voci che la usano mostrano il nuovo
        nome. Chiedi prima conferma all'utente.'''
        def lavoro(s: Sessione):
            client = s.client()
            prima = next((c.label for c in client.categorie if c.id == categoria_id), None)
            categoria = client.save_categoria(nome, categoria=categoria_id)
            logger.info('Rinominata categoria %s da socio %s', categoria_id, s.codice_socio)
            return {'messaggio': 'Categoria rinominata', 'nome_precedente': prima,
                    'categoria': {'id': categoria.id, 'nome': categoria.label}}
        return await esegui(lavoro)

    @server.tool(annotations=DISTRUTTIVA)
    async def elimina_categoria(categoria_id: int) -> dict[str, Any]:
        '''Elimina una categoria (id da elenca_categorie). NON SI PUÒ ANNULLARE: mostra prima la
        categoria all'utente e chiedi conferma esplicita.'''
        def lavoro(s: Sessione):
            client = s.client()
            nome = next((c.label for c in client.categorie if c.id == categoria_id), None)
            client.delete_categoria(categoria_id)
            logger.info('Eliminata categoria %s da socio %s', categoria_id, s.codice_socio)
            return {'messaggio': 'Categoria eliminata', 'categoria': {'id': categoria_id, 'nome': nome}}
        return await esegui(lavoro)

    @server.tool(annotations=SCRITTURA)
    async def crea_conto(nome: str, descrizione: str, tipo_id: int, data_inizio: str) -> dict[str, Any]:
        '''Crea un conto nell'incarico attivo: una banca, una cassa, una carta o un salvadanaio
        per soldi destinati a uno scopo (per i salvadanai di soldi che stanno in banca va bene il
        tipo "Altro Digitale"). tipo_id e il numero massimo di conti aperti da elenca_conti;
        data_inizio AAAA-MM-GG. Il conto comparirà nel rendiconto. Chiedi prima conferma.'''
        inizio = _data(data_inizio, 'data_inizio')

        def lavoro(s: Sessione):
            conto = s.client().save_conto(nome, descrizione=descrizione, idtipoconto=tipo_id, data_inizio=inizio)
            logger.info('Creato conto %s da socio %s', conto.id, s.codice_socio)
            return {'messaggio': 'Conto creato', 'conto': _conto(conto)}
        return await esegui(lavoro)

    @server.tool(annotations=DISTRUTTIVA)
    async def modifica_conto(
        conto_id: int,
        nome: Optional[str] = None,
        descrizione: Optional[str] = None,
        tipo_id: Optional[int] = None,
        data_inizio: Optional[str] = None,
        chiudi_dal: Optional[str] = None,
        riapri: bool = False,
    ) -> dict[str, Any]:
        '''Modifica un conto (id da elenca_conti con anche_chiusi=true): cambiano solo i campi
        indicati. Per chiudere un conto che non si usa più indicare chiudi_dal (AAAA-MM-GG, data di
        fine attività); riapri=true lo riapre. Chiedi prima conferma all'utente.'''
        inizio = _data(data_inizio, 'data_inizio')
        fine = _data(chiudi_dal, 'chiudi_dal')
        if riapri and fine is not None:
            raise ToolError('Indicare chiudi_dal oppure riapri, non entrambi')
        if all(v is None for v in (nome, descrizione, tipo_id, inizio, fine)) and not riapri:
            raise ToolError('Nessuna modifica indicata')

        def lavoro(s: Sessione):
            client = s.client()
            prima = next((c for c in client.list_conti_tutti() if c.id == conto_id), None)
            conto = client.save_conto(
                nome, conto=conto_id, descrizione=descrizione, idtipoconto=tipo_id, data_inizio=inizio,
                data_fine=None if riapri else (fine if fine is not None else INVARIATO))
            logger.info('Modificato conto %s da socio %s', conto_id, s.codice_socio)
            return {'messaggio': 'Conto modificato', 'prima': _conto(prima) if prima else None, 'dopo': _conto(conto)}
        return await esegui(lavoro)

    @server.tool(annotations=DISTRUTTIVA)
    async def elimina_conto(conto_id: int) -> dict[str, Any]:
        '''Elimina un conto senza voci né giroconti nell'anno attivo (un conto usato si chiude con
        modifica_conto e chiudi_dal). NON SI PUÒ ANNULLARE: mostra prima il conto all'utente e
        chiedi conferma esplicita.'''
        def lavoro(s: Sessione):
            client = s.client()
            conto = next((c for c in client.list_conti_tutti() if c.id == conto_id), None)
            client.delete_conto(conto_id)
            logger.info('Eliminato conto %s da socio %s', conto_id, s.codice_socio)
            return {'messaggio': 'Conto eliminato', 'conto': _conto(conto) if conto else {'id': conto_id}}
        return await esegui(lavoro)

    @server.tool(annotations=LETTURA)
    async def elenca_giroconti(conto_id: Optional[int] = None) -> dict[str, Any]:
        '''Elenca i giroconti (spostamenti di soldi tra due conti) dell'incarico e dell'anno attivi,
        eventualmente solo quelli che toccano un conto.'''
        def lavoro(s: Sessione):
            client = s.client()
            giroconti = [g for g in client.list_giroconti()
                         if conto_id is None or conto_id in (g.da_conto_id, g.a_conto_id)]
            return {**_stato(client), 'giroconti': [_giroconto(g) for g in giroconti]}
        return await esegui(lavoro)

    @server.tool(annotations=SCRITTURA)
    async def crea_giroconto(da_conto_id: int, a_conto_id: int, importo: float, data: str,
                             note: Optional[str] = None) -> dict[str, Any]:
        '''Registra un giroconto: soldi spostati da un conto a un altro dello stesso incarico
        (prelievo dalla banca alla cassa, versamento in banca, soldi messi in un salvadanaio...).
        Tool Bilancio crea un'uscita sul primo conto e un'entrata sul secondo. Importo in euro,
        maggiore di zero; data AAAA-MM-GG dentro l'anno attivo. Chiedi prima conferma.'''
        giorno = _data(data, 'data')

        def lavoro(s: Sessione):
            client = s.client()
            giroconto = client.save_giroconto(da_conto_id, a_conto_id, importo, giorno, note=note)
            logger.info('Creato giroconto %s da socio %s', giroconto.id, s.codice_socio)
            return {'messaggio': 'Giroconto registrato', **_stato(client), 'giroconto': _giroconto(giroconto)}
        return await esegui(lavoro)

    @server.tool(annotations=DISTRUTTIVA)
    async def modifica_giroconto(
        giroconto_id: int,
        da_conto_id: Optional[int] = None,
        a_conto_id: Optional[int] = None,
        importo: Optional[float] = None,
        data: Optional[str] = None,
        note: Optional[str] = None,
    ) -> dict[str, Any]:
        '''Modifica un giroconto (id da elenca_giroconti): cambiano solo i campi indicati, e Tool
        Bilancio aggiorna le due voci collegate. Chiedi prima conferma all'utente.'''
        giorno = _data(data, 'data')
        if all(v is None for v in (da_conto_id, a_conto_id, importo, giorno, note)):
            raise ToolError('Nessuna modifica indicata')

        def lavoro(s: Sessione):
            client = s.client()
            prima = next((g for g in client.list_giroconti() if g.id == giroconto_id), None)
            giroconto = client.save_giroconto(da_conto_id, a_conto_id, importo, giorno,
                                              note=note if note is not None else INVARIATO, giroconto=giroconto_id)
            logger.info('Modificato giroconto %s da socio %s', giroconto_id, s.codice_socio)
            return {'messaggio': 'Giroconto modificato', 'prima': _giroconto(prima) if prima else None,
                    'dopo': _giroconto(giroconto)}
        return await esegui(lavoro)

    @server.tool(annotations=DISTRUTTIVA)
    async def elimina_giroconto(giroconto_id: int) -> dict[str, Any]:
        '''Elimina un giroconto (id da elenca_giroconti) e le sue due voci. NON SI PUÒ ANNULLARE:
        mostra prima il giroconto all'utente e chiedi conferma esplicita.'''
        def lavoro(s: Sessione):
            client = s.client()
            giroconto = next((g for g in client.list_giroconti() if g.id == giroconto_id), None)
            client.delete_giroconto(giroconto_id)
            logger.info('Eliminato giroconto %s da socio %s', giroconto_id, s.codice_socio)
            return {'messaggio': 'Giroconto eliminato',
                    'giroconto': _giroconto(giroconto) if giroconto else {'id': giroconto_id}}
        return await esegui(lavoro)

    # --- Importazione di estratti conto e operazioni in blocco

    @server.tool(annotations=LETTURA)
    async def analizza_movimenti(
        conto_id: int,
        movimenti: list[MovimentoEstratto],
        usa_anno_precedente: bool = True,
        tolleranza_giorni: int = 3,
        saldo_estratto_conto: Optional[float] = None,
    ) -> dict[str, Any]:
        '''Analizza le righe di un estratto conto (per esempio da un CSV della banca, letto da te)
        prima di importarle nel conto indicato. Non scrive nulla. Per ogni riga dice se è già
        registrata (stesso importo e data vicina sul conto), se sembra un giroconto (prelievi,
        versamenti, ricariche, o una voce opposta già presente su un altro conto) e propone tipo e
        categoria in base alle voci simili già registrate quest'anno e l'anno precedente.
        Con saldo_estratto_conto (saldo finale dell'estratto) controlla se dopo l'importazione
        il saldo del conto tornerebbe.
        Poi prepara la tabella con descrizioni chiare, mostrala all'utente con inserisci_voci in
        solo_verifica e, dopo la sua conferma, inserisci.'''
        if not movimenti:
            raise ToolError('Nessun movimento da analizzare')
        if len(movimenti) > MAX_MOVIMENTI:
            raise ToolError(f'Troppi movimenti ({len(movimenti)}): al massimo {MAX_MOVIMENTI} per volta')
        tolleranza = max(0, min(tolleranza_giorni, 10))
        righe = []
        for i, m in enumerate(movimenti, start=1):
            giorno = _data(m.data, f'riga {i}: data')
            if round(m.importo, 2) == 0:
                raise ToolError(f'Riga {i}: importo zero')
            righe.append(importazione.Movimento(i, giorno, round(m.importo, 2), (m.causale or '').strip()))

        def lavoro(s: Sessione):
            client = s.client()
            if conto_id not in {c.id for c in client.conti}:
                raise ValueError(f'Il conto {conto_id} non è tra i conti attivi: usa elenca_conti')
            anno = client.anno_esercizio_active
            tutte = client.list_voci(includi_saldi_calcolati=True)
            giroconti = client.list_giroconti()
            voci_anno = _voci_note([v for v in tutte if not v.is_saldo_calcolato], giroconti)
            storico = [v for v in voci_anno
                       if not v.raccolta_fondi and not (v.tipo_id is None and v.giroconto_id is None)]
            precedente = _anno_precedente(client) if usa_anno_precedente else None
            if precedente is not None:
                storico += [v for v in _voci_note(client.list_voci(anno=precedente), [], client=client)
                            if not v.raccolta_fondi]
            analisi = importazione.analizza(righe, conto_id, voci_anno, storico, tolleranza)

            inizio, fine = anno.start.astimezone(ROME).date(), anno.end.astimezone(ROME).date()
            for riga, m in zip(analisi, righe):
                if not inizio <= m.data <= fine:
                    riga['stato'] = 'fuori_anno'
            conteggi: dict[str, int] = {}
            for riga in analisi:
                conteggi[riga['stato']] = conteggi.get(riga['stato'], 0) + 1
            risultato = {
                **_stato(client),
                'conto': next(c.label for c in client.conti if c.id == conto_id),
                'anno_precedente_usato': precedente.longlabel if precedente else None,
                'riepilogo': conteggi,
                'movimenti': analisi,
            }
            if saldo_estratto_conto is not None:
                ultimo = max(m.data for m in righe)
                saldo_tb = sum(v.importo for v in tutte if v.conto and v.conto.id == conto_id
                               and v.data_operazione and v.data_operazione.astimezone(ROME).date() <= ultimo)
                da_registrare = sum(r['importo'] for r in analisi if r['stato'] in ('nuovo', 'probabile_giroconto'))
                dopo = round(saldo_tb + da_registrare, 2)
                risultato['controllo_saldo'] = {
                    'al': ultimo.isoformat(),
                    'saldo_tool_bilancio_ora': round(saldo_tb, 2),
                    'movimenti_da_registrare': round(da_registrare, 2),
                    'saldo_dopo_importazione': dopo,
                    'saldo_estratto_conto': round(saldo_estratto_conto, 2),
                    'differenza': round(saldo_estratto_conto - dopo, 2),
                }
            return risultato
        return await esegui(lavoro)

    @server.tool(annotations=SCRITTURA)
    async def inserisci_voci(
        voci: list[NuovaVoce],
        solo_verifica: bool = False,
        ammetti_doppioni: bool = False,
    ) -> dict[str, Any]:
        '''Inserisce più voci (e giroconti) insieme nell'incarico e nell'anno attivi, per esempio
        da un estratto conto. Prima controlla tutte le righe: se una non va bene non scrive nulla
        e dice quali correggere.
        Uso: prima chiamalo con solo_verifica=true e mostra all'utente la tabella completa che
        restituisce (data, conto, entrata/uscita, importo, tipo o giroconto, categoria,
        descrizione); poi, dopo una sola conferma esplicita dell'utente per tutta la tabella,
        richiamalo con le stesse voci e solo_verifica=false. SCRIVE NEL BILANCIO REALE.
        Le righe uguali a voci già presenti (stesso conto, data, importo e descrizione) vengono
        rifiutate, a meno di ammetti_doppioni=true. Al massimo 100 righe per volta.'''
        if not voci:
            raise ToolError('Nessuna voce da inserire')
        if len(voci) > MAX_SCRITTURE:
            raise ToolError(f'Troppe righe ({len(voci)}): al massimo {MAX_SCRITTURE} per volta')
        righe = [_prepara_nuova(i, v) for i, v in enumerate(voci, start=1)]

        def lavoro(s: Sessione):
            client = s.client()
            conti = {c.id: c for c in client.conti}
            categorie = {c.id: c for c in client.categorie}
            esistenti = client.list_voci()
            giroconti = client.list_giroconti()
            tabella, errori, operazioni = [], [], []
            for i, v, giorno in righe:
                try:
                    if v.conto_id not in conti:
                        raise ValueError(f'il conto {v.conto_id} non è tra i conti attivi')
                    if v.giroconto_con_conto_id is not None:
                        da, a = ((v.conto_id, v.giroconto_con_conto_id) if v.verso == 'uscita'
                                 else (v.giroconto_con_conto_id, v.conto_id))
                        g = client.save_giroconto(da, a, v.importo, giorno, note=v.descrizione, solo_verifica=True)
                        if not ammetti_doppioni and any(
                                (x.da_conto_id, x.a_conto_id, round(x.importo, 2)) == (da, a, g.importo)
                                and x.data and x.data.astimezone(ROME).date() == giorno for x in giroconti):
                            raise ValueError('esiste già un giroconto uguale (stessi conti, data e importo)')
                        tabella.append({'riga': i, 'data': giorno.isoformat(), 'operazione': 'giroconto',
                                        'da_conto': conti[da].label, 'a_conto': conti[a].label,
                                        'importo': g.importo, 'descrizione': v.descrizione})
                        operazioni.append((i, 'giroconto', (da, a, g.importo, giorno, v.descrizione)))
                        continue
                    if v.categoria_id is not None and v.categoria_id not in categorie:
                        raise ValueError(f'la categoria {v.categoria_id} non esiste')
                    dettagli = DettagliVoce(importo=v.importo, idtipo=v.tipo_id)
                    voce = VoceBilancio(
                        descrizione=v.descrizione,
                        conto=conti[v.conto_id],
                        categoria=categorie.get(v.categoria_id) if v.categoria_id is not None else None,
                        data_operazione=create_localized_datetime(giorno.year, giorno.month, giorno.day),
                        dati_entrata=dettagli if v.verso == 'entrata' else None,
                        dati_uscita=dettagli if v.verso == 'uscita' else None,
                    )
                    tipo = client.valida_voce(voce)
                    segno = 1 if v.verso == 'entrata' else -1
                    if not ammetti_doppioni and any(
                            e.conto and e.conto.id == v.conto_id and round(e.importo - segno * v.importo, 2) == 0
                            and e.data_operazione and e.data_operazione.astimezone(ROME).date() == giorno
                            and (e.descrizione or '').strip().lower() == v.descrizione.lower() for e in esistenti):
                        raise ValueError('esiste già una voce uguale (stesso conto, data, importo e descrizione)')
                    tabella.append({'riga': i, 'data': giorno.isoformat(), 'operazione': v.verso,
                                    'conto': conti[v.conto_id].label, 'importo': v.importo,
                                    'tipo': tipo.label, 'categoria': voce.categoria.label if voce.categoria else None,
                                    'descrizione': v.descrizione})
                    operazioni.append((i, 'voce', voce))
                except ValueError as e:
                    errori.append(f'riga {i}: {e}')
            if errori:
                raise ToolError('Nessuna voce inserita. Da correggere:\n' + '\n'.join(errori[:30]))
            if solo_verifica:
                return {**_stato(client), 'solo_verifica': True, 'righe': len(tabella), 'tabella': tabella,
                        'messaggio': "Tutte le righe sono valide. Mostra la tabella all'utente e chiedi conferma."}
            return _scrivi_in_blocco(s, operazioni, len(righe), tabella)
        return await esegui(lavoro)

    @server.tool(annotations=DISTRUTTIVA)
    async def modifica_voci(modifiche: list[ModificaVoce], solo_verifica: bool = False) -> dict[str, Any]:
        '''Modifica più voci insieme (per esempio per correggere tipo o categoria di molte voci).
        Per ogni voce cambiano solo i campi indicati. Prima controlla tutte le modifiche: se una
        non va bene non scrive nulla.
        Uso: prima chiamalo con solo_verifica=true e mostra all'utente la tabella completa delle
        voci prima e dopo; poi, dopo una sola conferma esplicita dell'utente per tutta la tabella,
        richiamalo con solo_verifica=false. MODIFICA IL BILANCIO REALE E NON SI PUÒ ANNULLARE.
        Al massimo 100 voci per volta.'''
        if not modifiche:
            raise ToolError('Nessuna modifica indicata')
        if len(modifiche) > MAX_SCRITTURE:
            raise ToolError(f'Troppe modifiche ({len(modifiche)}): al massimo {MAX_SCRITTURE} per volta')
        if len({m.voce_id for m in modifiche}) != len(modifiche):
            raise ToolError('La stessa voce compare più volte: unire le modifiche in una sola riga')
        righe = [(i, m, _argomenti_modifica(i, m)) for i, m in enumerate(modifiche, start=1)]

        def lavoro(s: Sessione):
            client = s.client()
            tabella, errori = [], []
            for i, m, argomenti in righe:
                try:
                    prima = client.get_voce(m.voce_id)
                    dopo = client.update_voce(m.voce_id, conto_attuale=prima.conto, solo_verifica=True, **argomenti)
                    tabella.append({'riga': i, 'voce_id': m.voce_id, 'prima': _voce(prima), 'dopo': _voce(dopo)})
                except ValueError as e:
                    errori.append(f'riga {i} (voce {m.voce_id}): {e}')
            if errori:
                raise ToolError('Nessuna voce modificata. Da correggere:\n' + '\n'.join(errori[:30]))
            if solo_verifica:
                return {**_stato(client), 'solo_verifica': True, 'righe': len(tabella), 'tabella': tabella,
                        'messaggio': "Tutte le modifiche sono valide. Mostra la tabella all'utente e chiedi conferma."}
            fatte = []
            for n, (i, m, argomenti) in enumerate(righe):
                if n:
                    time.sleep(PAUSA_SCRITTURE)
                try:
                    salvata = client.update_voce(m.voce_id, **argomenti)
                except Exception as e:
                    logger.warning('Modifica in blocco interrotta alla riga %s: %s', i, type(e).__name__)
                    return {'completato': False, 'modificate': fatte,
                            'non_modificate': [r[1].voce_id for r in righe[n:]],
                            'errore': f'riga {i} (voce {m.voce_id}): {_traduci_errore(e)}',
                            'messaggio': "Interrotto: le voci in 'modificate' sono state salvate, le altre no."}
                logger.info('Modificata voce %s (in blocco) da socio %s', m.voce_id, s.codice_socio)
                fatte.append(_voce(salvata))
            return {'completato': True, **_stato(client), 'modificate': fatte,
                    'messaggio': f'{len(fatte)} voci modificate'}
        return await esegui(lavoro)


def _prepara_nuova(i: int, v: NuovaVoce):
    giorno = _data(v.data, f'riga {i}: data')
    v.descrizione = (v.descrizione or '').strip()
    if not v.descrizione:
        raise ToolError(f'Riga {i}: la descrizione è obbligatoria')
    if len(v.descrizione) > 250:
        raise ToolError(f'Riga {i}: la descrizione è troppo lunga (massimo 250 caratteri)')
    v.importo = round(v.importo, 2)
    if v.importo <= 0:
        raise ToolError(f"Riga {i}: l'importo deve essere maggiore di zero (il verso dice se è entrata o uscita)")
    if (v.tipo_id is None) == (v.giroconto_con_conto_id is None):
        raise ToolError(f'Riga {i}: indicare tipo_id oppure giroconto_con_conto_id (uno dei due)')
    if v.giroconto_con_conto_id is not None and v.categoria_id is not None:
        raise ToolError(f'Riga {i}: un giroconto non ha categoria')
    return i, v, giorno


def _argomenti_modifica(i: int, m: ModificaVoce) -> dict[str, Any]:
    descrizione = m.descrizione.strip() if m.descrizione is not None else None
    if descrizione is not None and not 0 < len(descrizione) <= 250:
        raise ToolError(f'Riga {i}: descrizione vuota o troppo lunga')
    importo = round(m.importo, 2) if m.importo is not None else None
    if importo is not None and importo <= 0:
        raise ToolError(f"Riga {i}: l'importo deve essere maggiore di zero")
    if m.togli_categoria and m.categoria_id is not None:
        raise ToolError(f'Riga {i}: indicare categoria_id oppure togli_categoria, non entrambi')
    giorno = _data(m.data, f'riga {i}: data')
    if all(x is None for x in (descrizione, giorno, importo, m.verso, m.tipo_id, m.conto_id, m.categoria_id)) \
            and not m.togli_categoria:
        raise ToolError(f'Riga {i}: nessuna modifica indicata')
    return {
        'descrizione': descrizione, 'data_operazione': giorno, 'importo': importo, 'verso': m.verso,
        'idtipo': m.tipo_id, 'conto': m.conto_id,
        'categoria': None if m.togli_categoria else (m.categoria_id if m.categoria_id is not None else INVARIATO),
    }


def _scrivi_in_blocco(s: Sessione, operazioni: list, totale: int, tabella: list) -> dict[str, Any]:
    '''Scrive una riga alla volta con una pausa; al primo errore si ferma e dice cosa è stato scritto'''
    client = s.client()
    fatte = []
    for n, (i, specie, dati) in enumerate(operazioni):
        if n:
            time.sleep(PAUSA_SCRITTURE)
        try:
            if specie == 'giroconto':
                da, a, importo, giorno, note = dati
                g = client.save_giroconto(da, a, importo, giorno, note=note)
                logger.info('Creato giroconto %s (in blocco) da socio %s', g.id, s.codice_socio)
                fatte.append({'riga': i, 'giroconto': _giroconto(g)})
            else:
                inserita = client.post_voce(dati)
                logger.info('Inserita voce %s (in blocco) da socio %s', inserita.id, s.codice_socio)
                fatte.append({'riga': i, 'voce': _voce(inserita)})
        except Exception as e:
            logger.warning('Inserimento in blocco interrotto alla riga %s: %s', i, type(e).__name__)
            return {'completato': False, 'inserite': fatte, 'righe_non_inserite': [o[0] for o in operazioni[n:]],
                    'errore': f'riga {i}: {_traduci_errore(e)}',
                    'messaggio': "Interrotto: le righe in 'inserite' sono state salvate, le altre no. "
                                 'Correggi e reinvia solo le righe non inserite.'}
    return {'completato': True, **_stato(client), 'inserite': fatte,
            'messaggio': f'{len(fatte)} righe inserite su {totale}'}


def _anno_precedente(client: ToolBilancioClient):
    attivo = client.anno_esercizio_active
    precedenti = [a for a in client.anni_esercizio or [] if a.end <= attivo.start]
    return max(precedenti, key=lambda a: a.end) if precedenti else None


def _voci_note(voci: list[VoceBilancio], giroconti: list[Giroconto],
               client: Optional[ToolBilancioClient] = None) -> list[importazione.VoceNota]:
    '''
    Voci ridotte per l'analisi. Con `client` le voci sono di un altro anno: i tipi vengono
    ricondotti a quelli dell'anno attivo per descrizione (gli id cambiano ogni anno).
    '''
    per_voce = {}
    for g in giroconti:
        per_voce[g.da_voce_id] = (g.id, g.a_conto_id)
        per_voce[g.a_voce_id] = (g.id, g.da_conto_id)
    tipi_attuali: dict[tuple, Optional[int]] = {}
    if client is not None:
        for t in client.get_tipi_voce():
            chiave = (t.verso, (t.label or '').strip().lower())
            tipi_attuali[chiave] = None if chiave in tipi_attuali else t.id  # se ambiguo, nessun id
    risultato = []
    for v in voci:
        if v.is_saldo_calcolato or v.is_saldoiniziale or v.is_saldoiniziale_manuale or not v.id:
            continue
        dettagli = v.dati_entrata if v.is_entrata else v.dati_uscita
        tipo_id = dettagli.idtipo if dettagli else None
        tipo = (dettagli.descrizionetipo or dettagli.codicetipo) if dettagli else None
        if client is not None:
            verso = 'entrata' if v.is_entrata else 'uscita'
            tipo_id = tipi_attuali.get((verso, (tipo or '').strip().lower()))
        # I movimenti delle raccolte fondi hanno id di un'altra tabella: non vanno confusi con le voci
        giroconto_id, altro = (None, None) if v.is_movimento_raccolta_fondi else per_voce.get(v.id, (None, None))
        risultato.append(importazione.VoceNota(
            id=v.id,
            data=v.data_operazione.astimezone(ROME).date() if v.data_operazione else None,
            importo=round(v.importo, 2),
            descrizione=v.descrizione or '',
            conto_id=v.conto.id if v.conto else None,
            tipo_id=tipo_id,
            tipo=tipo,
            categoria_id=v.categoria.id if v.categoria else None,
            categoria=v.categoria.label if v.categoria else None,
            giroconto_id=giroconto_id,
            altro_conto_id=altro,
            anno_precedente=client is not None,
            raccolta_fondi=v.is_movimento_raccolta_fondi,
        ))
    return risultato
