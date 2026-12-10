'''
Analisi dei movimenti di un estratto conto prima dell'importazione: movimenti già registrati,
probabili giroconti e classificazione suggerita in base alle voci già presenti.

Qui non ci sono chiamate a Tool Bilancio: gli strumenti passano i dati già letti.
'''
import datetime
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Optional

# Parole che nelle causali bancarie non dicono nulla sul contenuto del movimento
PAROLE_VUOTE = frozenset('''
    a ad al alla alle allo agli ai da dal dalla dai dagli de del della delle dello dei degli di in
    il lo la le gli i un una uno e ed o per con su tra fra nel nella nei sul sulla che non
    bonifico bonifici bonif bon sepa sct sdd inst istantaneo favore vostro vostra vs ns nostro
    ordine ord ordinante beneficiario benef caus causale data dt valuta val operazione oper op rif
    riferimento trn cro id addebito accredito disposizione disp eseguito eseguita pagamento pag
    presso euro eur iban bic codice cod numero num nr n ore tramite mezzo internet banking
    home online app mandato debitore creditore incasso ricevuto ricevuta emesso emessa
    srl spa snc sas
'''.split())

# Indizi di uno spostamento di soldi tra conti dello stesso incarico
INDIZI_GIROCONTO = (
    'prelievo', 'prelevamento', 'prel ', 'atm', 'bancomat', 'versamento contanti', 'vers contanti',
    'versamento effettuato', 'giroconto', 'giro conto', 'ricarica', 'trasferimento tra',
)

SOGLIA_SIMILITUDINE = 0.35
MAX_SUGGERIMENTI = 3


def parole(testo: Optional[str]) -> frozenset:
    '''Radici delle parole significative di una causale o descrizione'''
    if not testo:
        return frozenset()
    testo = unicodedata.normalize('NFKD', testo).encode('ascii', 'ignore').decode().lower()
    return frozenset(p[:6] for p in re.findall(r'[a-z]+', testo) if len(p) >= 3 and p not in PAROLE_VUOTE)


def similitudine(causale: frozenset, descrizione: frozenset) -> float:
    '''Quanto una descrizione già usata si ritrova nella causale (0-1)'''
    if not causale or not descrizione:
        return 0.0
    comuni = len(causale & descrizione)
    return 0.7 * comuni / len(descrizione) + 0.3 * comuni / len(causale)


@dataclass
class Movimento:
    indice: int
    data: datetime.date
    importo: float
    '''Con segno: positivo entrata, negativo uscita'''
    causale: str


@dataclass
class VoceNota:
    '''Voce già presente in Tool Bilancio, ridotta a quello che serve all'analisi'''
    id: int
    data: Optional[datetime.date]
    importo: float
    '''Con segno'''
    descrizione: str
    conto_id: Optional[int]
    tipo_id: Optional[int] = None
    '''Id del tipo nell'anno attivo (None se non riconducibile)'''
    tipo: Optional[str] = None
    categoria_id: Optional[int] = None
    categoria: Optional[str] = None
    giroconto_id: Optional[int] = None
    altro_conto_id: Optional[int] = None
    '''Per le voci di un giroconto, il conto dall'altra parte'''
    anno_precedente: bool = False
    raccolta_fondi: bool = False
    '''Movimento di una raccolta fondi: conta per i doppioni, non per i suggerimenti'''
    parole: frozenset = field(default=frozenset(), repr=False)

    def __post_init__(self):
        if not self.parole:
            self.parole = parole(self.descrizione)

    @property
    def verso(self) -> str:
        return 'entrata' if self.importo > 0 else 'uscita'

    def riassunto(self) -> dict:
        return {
            'id': self.id,
            'data': self.data.isoformat() if self.data else None,
            'descrizione': self.descrizione,
            'importo': round(self.importo, 2),
            'conto_id': self.conto_id,
            **({'giroconto_id': self.giroconto_id} if self.giroconto_id else {}),
            **({'raccolta_fondi': True} if self.raccolta_fondi else {}),
        }


def abbina_gia_presenti(movimenti: list[Movimento], voci_conto: list[VoceNota],
                        tolleranza_giorni: int) -> dict[int, VoceNota]:
    '''
    Abbina uno a uno i movimenti alle voci del conto con lo stesso importo e una data vicina
    (la banca può usare la data valuta), preferendo le date più vicine. Ritorna indice -> voce.
    '''
    candidati = []
    for m in movimenti:
        for v in voci_conto:
            if v.data is None or round(v.importo - m.importo, 2) != 0:
                continue
            distanza = abs((v.data - m.data).days)
            if distanza <= tolleranza_giorni:
                somiglianza = similitudine(parole(m.causale), v.parole)
                candidati.append((distanza, -somiglianza, m.indice, (v.raccolta_fondi, v.id), v))
    abbinati: dict[int, VoceNota] = {}
    usate: set[tuple] = set()
    for _, _, indice, voceid, voce in sorted(candidati, key=lambda c: c[:4]):
        if indice not in abbinati and voceid not in usate:
            abbinati[indice] = voce
            usate.add(voceid)
    return abbinati


def indizio_giroconto(m: Movimento, altre_voci: list[VoceNota], tolleranza_giorni: int) -> Optional[dict]:
    '''
    Motivi per cui il movimento sembra un giroconto: parole tipiche nella causale, oppure una
    voce di importo opposto su un altro conto in una data vicina (forse già registrata dall'altra
    parte come voce normale o come giroconto).
    '''
    testo = ' ' + unicodedata.normalize('NFKD', m.causale).encode('ascii', 'ignore').decode().lower() + ' '
    motivi = [f'la causale contiene "{i.strip()}"' for i in INDIZI_GIROCONTO if i in testo]
    contropartite = [
        v for v in altre_voci
        if v.data is not None and round(v.importo + m.importo, 2) == 0
        and abs((v.data - m.data).days) <= tolleranza_giorni
    ]
    if contropartite:
        motivi.append('sul conto dall\'altra parte c\'è già una voce di importo opposto')
    if not motivi:
        return None
    return {'motivi': motivi, 'voci_altro_conto': [v.riassunto() for v in contropartite[:3]]}


def suggerisci(m: Movimento, storico: list[VoceNota]) -> list[dict]:
    '''
    Classificazioni usate per voci simili: raggruppa per verso, tipo, categoria (o giroconto con
    lo stesso conto) e ordina per somiglianza della descrizione con la causale, con un piccolo
    vantaggio per lo stesso importo (spese ricorrenti) e per le voci dell'anno attivo.
    '''
    causale = parole(m.causale)
    verso = 'entrata' if m.importo > 0 else 'uscita'
    gruppi: dict[tuple, dict] = {}
    for v in storico:
        if v.verso != verso:
            continue
        punteggio = similitudine(causale, v.parole)
        stesso_importo = round(abs(v.importo) - abs(m.importo), 2) == 0
        if stesso_importo:
            punteggio += 0.2 if punteggio > 0 else 0.15
        if punteggio < SOGLIA_SIMILITUDINE:
            continue
        if not v.anno_precedente:
            punteggio += 0.05
        if v.giroconto_id:
            chiave = ('giroconto', v.altro_conto_id)
        else:
            if v.tipo_id is None and v.tipo is None:
                continue
            chiave = ('voce', v.tipo_id, v.tipo, v.categoria_id)
        gruppo = gruppi.setdefault(chiave, {'punteggio': 0.0, 'volte': 0, 'esempi': [], 'voce': v})
        gruppo['volte'] += 1
        if punteggio > gruppo['punteggio']:
            gruppo['punteggio'] = punteggio
            gruppo['voce'] = v
        if len(gruppo['esempi']) < 2 and v.descrizione not in gruppo['esempi']:
            gruppo['esempi'].append(v.descrizione)

    risultato = []
    for chiave, g in sorted(gruppi.items(), key=lambda kv: (-kv[1]['punteggio'], -kv[1]['volte'])):
        v = g['voce']
        base = {'affidabilita': round(min(g['punteggio'], 1.0), 2), 'voci_simili': g['volte'],
                'esempi_descrizione': g['esempi']}
        if chiave[0] == 'giroconto':
            risultato.append({'giroconto_con_conto_id': v.altro_conto_id, **base})
        else:
            risultato.append({
                'tipo_id': v.tipo_id,
                'tipo': v.tipo,
                **({'nota': "tipo dell'anno precedente non presente quest'anno: sceglierne uno"}
                   if v.tipo_id is None else {}),
                'categoria_id': v.categoria_id,
                'categoria': v.categoria,
                **base,
            })
        if len(risultato) >= MAX_SUGGERIMENTI:
            break
    return risultato


def analizza(movimenti: list[Movimento], conto_id: int, voci_anno: list[VoceNota], storico: list[VoceNota],
             tolleranza_giorni: int = 3) -> list[dict]:
    '''
    voci_anno: voci dell'anno attivo su tutti i conti (per i doppioni e i giroconti);
    storico: voci da cui imparare le classificazioni (anno attivo ed eventualmente precedente).
    '''
    voci_conto = [v for v in voci_anno if v.conto_id == conto_id]
    altre_voci = [v for v in voci_anno if v.conto_id != conto_id]
    gia_presenti = abbina_gia_presenti(movimenti, voci_conto, tolleranza_giorni)
    risultato = []
    for m in movimenti:
        riga = {
            'indice': m.indice,
            'data': m.data.isoformat(),
            'importo': round(m.importo, 2),
            'verso': 'entrata' if m.importo > 0 else 'uscita',
            'causale': m.causale,
        }
        if m.indice in gia_presenti:
            riga['stato'] = 'gia_presente'
            riga['voce_esistente'] = gia_presenti[m.indice].riassunto()
        else:
            giroconto = indizio_giroconto(m, altre_voci, tolleranza_giorni)
            riga['stato'] = 'probabile_giroconto' if giroconto else 'nuovo'
            if giroconto:
                riga['giroconto'] = giroconto
            riga['suggerimenti'] = suggerisci(m, storico)
        risultato.append(riga)
    return risultato
