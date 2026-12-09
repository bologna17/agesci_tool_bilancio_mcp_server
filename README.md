# Server MCP per AGESCI Tool Bilancio

Permette a capi e tesorieri di leggere e inserire voci di prima nota su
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

Non è possibile modificare o eliminare voci.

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
