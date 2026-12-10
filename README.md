# Server MCP per AGESCI Tool Bilancio

Permette a capi e tesorieri di leggere, inserire, modificare ed eliminare voci di prima nota su
[AGESCI Tool Bilancio](https://bilancio.agesci.it/) parlando con un assistente, ciascuno con le
proprie credenziali e i permessi del proprio incarico.

Usa la libreria non ufficiale
[agesci_tool_bilancio_pyhelper](https://github.com/bologna17/agesci_tool_bilancio_pyhelper)
(fork di [Agno94/agesci_tool_bilancio_pyhelper](https://github.com/Agno94/agesci_tool_bilancio_pyhelper)).
Tool Bilancio non ha API pubbliche: se il servizio cambia, il server può smettere di funzionare.

## Strumenti

| Strumento | Tipo |
| --- | --- |
| `elenca_incarichi`, `scegli_incarico` | lettura / scelta |
| `elenca_anni_esercizio`, `scegli_anno_esercizio` | lettura / scelta |
| `elenca_conti`, `elenca_categorie` | lettura |
| `elenca_tipi_entrata_uscita` | lettura |
| `cerca_voci` | lettura |
| `inserisci_voce` | scrittura (nel bilancio reale) |
| `modifica_voce`, `elimina_voce` | scrittura distruttiva (nel bilancio reale, non si annulla) |

Le istruzioni e le descrizioni degli strumenti chiedono all'assistente di riepilogare ogni
scrittura e di farsela confermare dall'utente; le annotazioni MCP (`readOnlyHint`,
`destructiveHint`) permettono al client di chiedere un'autorizzazione in più. Prima dell'invio il
server ripete i controlli dell'app web (incarico, anno modificabile e non bloccato, conto, tipo,
date). Voci consolidate, saldi iniziali e raccolte fondi occasionali restano da gestire nell'app
web.

Il server si presenta ai client come **Tool Bilancio MCP**, con un'icona servita su `/icona.svg`
e `/icona.png`. `/robots.txt` chiede ai motori di ricerca di non indicizzare il servizio.

## Sviluppo

```bash
python3 -m venv .venv
.venv/bin/pip install -e /percorso/agesci_tool_bilancio_pyhelper   # oppure dal repository, al tag indicato in pyproject.toml
.venv/bin/pip install --no-deps -e .
.venv/bin/pip install 'mcp>=2.3,<3' pytest responses flake8
.venv/bin/pytest
```

I test simulano Tool Bilancio e non chiamano il servizio reale.

## Uso locale (stdio)

```bash
TB_CODICE_SOCIO=... TB_PASSWORD=... bilancio-mcp stdio
```

Le credenziali servono solo per il login iniziale e non vengono salvate.

## Servizio web con login per utente (http)

```bash
BILANCIO_MCP_URL=https://mcp.esempio.it bilancio-mcp http
```

L'assistente si collega a `https://mcp.esempio.it/mcp` come connettore personalizzato. Al primo
uso viene aperta la pagina `/login` del server: l'utente inserisce codice socio e password
BuonaStrada, il server accede a Tool Bilancio, scarta la password e tiene solo il token di
accesso, che dura 7 giorni. Alla scadenza viene chiesto un nuovo login.

| Variabile | Significato | Predefinito |
| --- | --- | --- |
| `BILANCIO_MCP_URL` | indirizzo pubblico HTTPS, porta 443, senza percorso | obbligatoria |
| `BILANCIO_MCP_HOST`, `BILANCIO_MCP_PORTA` | dove ascolta il server (dietro un reverse proxy) | `127.0.0.1`, `8000` |
| `BILANCIO_MCP_DATI` | cartella per i client OAuth registrati | `dati` |
| `BILANCIO_MCP_GESTORE` | chi gestisce il servizio, mostrato nella pagina di login | |
| `BILANCIO_MCP_CONTATTO` | contatto mostrato nella pagina di login | |
| `BILANCIO_MCP_PROXY_FIDATI` | indirizzi del reverse proxy | `127.0.0.1` |

Devono essere raggiungibili da internet senza altre protezioni: `/mcp`, `/login`, `/authorize`,
`/token`, `/register`, `/revoke`, `/.well-known/...` e `/health`. La protezione è data dall'OAuth
del server.

Sessioni e token sono solo in memoria: dopo un riavvio del server gli utenti devono rifare il login.
I tentativi di login falliti sono limitati (5 ogni 15 minuti per indirizzo e per codice socio).

## Dipendenze bloccate

`requirements.txt` contiene le versioni esatte usate in produzione (Python 3.11, Linux x86_64).
Per rigenerarlo da qualunque macchina, dopo aver cambiato le dipendenze in `pyproject.toml`:

```bash
pip install --dry-run --ignore-installed --report report.json \
    --python-version 3.11 --implementation cp --abi cp311 \
    --platform manylinux_2_36_x86_64 --platform manylinux2014_x86_64 --only-binary=:all: \
    --target /tmp/vuoto "mcp>=2.3,<3" uvicorn requests pyjwt pytz
```

e riportare nel file nome e versione dei pacchetti elencati in `report.json` (`install[].metadata`).
