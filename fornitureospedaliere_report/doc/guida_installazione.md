# SC Forniture Ospedaliere — Stampe: guida di installazione

Modulo `fornitureospedaliere_report`, versione 19.0.1.0.1, Odoo 19 Community + OCA. Guida del 02/12/2026, scritta
sul db `fornitureospedaliere19` e aggiornata sul db `fornitureospedaliere19_travaso3`. Schermate prese da utenti reali non amministratori.

## 1. Cosa fa

Ridisegna in QWeb le stampe che la 6.1 faceva con i modelli ODT (Aeroo), con la stessa impaginazione: stessi
caratteri liberi (DejaVu e Liberation; niente Tahoma), stesse righe, stessi salti pagina. Il collaudo del 02/12 su 98 documenti misura uno scarto verticale
medio fra 0,17 e 0,99 punti per stampa e il 96-100% delle parole uguali (dettaglio in
`deliverables/fornitureospedaliere_migrazione/stampe/collaudo_stampe.md`). Dopo il cambio di carattere del verbale e
l'etichetta vuota finale (19.0.1.0.1) i 96 documenti del collaudo hanno tutti le stesse pagine della 6.1
(`stampe/collaudo_travaso3/collaudo_dejavu.md`).

| Stampa (voce del menu ⚙ › Stampa) | Su quale documento | Prende il posto di |
|---|---|---|
| Fattura | fattura e nota di credito cliente | «Fatture» e «Fatture senza pagamento» standard (tolte dal menu) |
| Preventivo / Ordine | preventivo, ordine di vendita, consuntivo | stampa standard del preventivo e quella del generatore di preventivi PDF (tolte dal menu) |
| Ordine di acquisto, Richiesta di preventivo | ordine fornitore | le due stampe standard di Acquisti (stesso record, nuovo modello) |
| DdT, DDT Senza Seriali | DDT (*Magazzino › Operazioni › DdT*) | stampa DDT di `l10n_it_delivery_note` (stesso record, nuovo modello) |
| Verbale di Collaudo, Stampa Cartellino Verde, Stampa Etichetta Verde | consegna (*Magazzino › Operazioni › Consegne*) | — (nuove) |
| Ordine di Lavoro | riparazione | stampa standard della riparazione (stesso record) |
| Rapporto Tecnico | rapporto tecnico (ordine di Assistenza sul campo) | stampa standard dell'ordine di assistenza (stesso record) |

Quando un documento ha una sola stampa (fattura, riparazione, rapporto tecnico) la voce è direttamente sotto ⚙,
senza il sottomenu «Stampa».

![Il menu della fattura](img/stampa_fattura.png)

![Il menu Stampa dell'ordine di vendita](img/stampa_ordine_vendita.png)

![Il menu Stampa della consegna: verbale e cartellini](img/stampa_verbale_cartellini.png)

Altro che il modulo fa:
- legge i dati migrati dalla 6.1 (codici cliente, banca Ri.Ba., referente, note e sconti di riga, origine,
  riparazione), quelli del modulo `fornitureospedaliere_base`;
- segna «S» (saldo) o «P» (parziale) sui movimenti del DDT quando la consegna è convalidata, come il wizard 6.1;
- stampa fattura e ordine fornitore sempre in italiano. La chiave di contesto `legacy_data_lang=en_US` ristampa un
  documento storico come il suo allegato 6.1, che a volte usciva con i testi inglesi.

## 2. Cosa non fa

- Non cambia dati: niente campi nuovi oltre a «Saldo (S/P)» sul movimento, niente importi.
- Non cambia il tracciato XML della fattura elettronica (`l10n_it_edi`). Cambia il PDF: la stampa 6.1 è il modello
  PDF dei registri di vendita (Contabilità › Configurazione › Registri › scheda «Registrazioni contabili», campo «Rendiconto fattura»),
  quindi è il PDF che parte con «Invia», che si scarica dal portale e che va negli Allegati della FatturaPA.
  Lo imposta lo step `access` della migrazione.
- Non riproduce l'ordine casuale con cui la 6.1 metteva i rapporti tecnici della stessa data nell'ordine di lavoro:
  il 19 li ordina per data decrescente.

## 3. Prerequisiti

- Il modulo `fornitureospedaliere_base` e le sue dipendenze OCA (vedi la sua guida).
- Moduli: `l10n_it_delivery_note`, `sale_management`, `sale_pdf_quote_builder` (si installa da solo con
  `sale_management`), `purchase`, `account`.
- **wkhtmltopdf 0.12.6 con Qt patchato** (`wkhtmltopdf --version` deve dire «with patched qt»). Senza patch le
  intestazioni e i salti pagina non tornano.
- Caratteri di sistema: `fonts-dejavu` e `fonts-liberation` (Debian/Ubuntu: `apt install fonts-dejavu
  fonts-liberation`). Il verbale di collaudo usa DejaVu Sans Condensed, che è nel modulo
  (`static/src/fonts/dejavu`, licenza Bitstream Vera, libera) con il nome «FO DejaVu Sans Condensed»: il server
  di solito ha solo `fonts-dejavu-core`, che il Condensed non lo contiene.
- **`web.base.url`** (o il parametro `report.url`) deve essere un indirizzo che il server raggiunge da sé.
  Se non lo raggiunge, wkhtmltopdf perde loghi e caratteri senza dare errore, e il verbale di collaudo esce vuoto:
  è successo nel collaudo con la porta 8034 spenta.

## 4. Installazione

```bash
./odoo/odoo-bin -c etc/odoo_fornitureospedaliere.conf -d <db> -i fornitureospedaliere_report --stop-after-init --no-http
```

Sul db di lavoro, con il lock:

```bash
flock <scratchpad>/fo19_upgrade.lock ./odoo/odoo-bin -c etc/odoo_fornitureospedaliere.conf -d fornitureospedaliere19 \
    -u fornitureospedaliere_report --stop-after-init --no-http
```

**Cosa crea o riscrive l'installazione**

- 7 formati carta (5 A4 per i documenti, A6 per il cartellino verde, 80×100 mm per l'etichetta).
- 6 stampe nuove: fattura, preventivo/ordine, DDT senza seriali, verbale di collaudo, cartellino verde, etichetta
  verde.
- 5 stampe standard **riscritte nello stesso record**: ordine fornitore, richiesta di preventivo, DDT, ordine di
  lavoro, rapporto tecnico. Il nome di «Ordine di lavoro» e «Rapporto tecnico» viene riscritto in ogni lingua a ogni
  aggiornamento, anche dopo un `-u` di `repair` o `fieldservice`.
- 4 stampe standard **tolte dal menu Stampa** (restano nel db): fattura, fattura senza pagamento, preventivo
  standard, preventivo del generatore PDF.
- Il campo «Saldo (S/P)» sui movimenti di magazzino.
- Nessun gruppo, nessuna regola.

**Cosa cambia per chi lavora**: tutte le stampe escono con la veste della 6.1. Le stampe standard di Odoo che il
modulo sostituisce non sono più nel menu. Chi convalida una consegna non vede differenze, ma il DDT stampa «S» o «P»
su ogni riga.

## 5. Configurazione, passo per passo

Le fa un amministratore (gruppo «Amministrazione: Impostazioni»).

1. **Indirizzo del server.** *Impostazioni › Tecnico › Parametri di sistema*: `web.base.url` con l'indirizzo
   pubblico. Se il server non lo raggiunge da sé (proxy, rete interna), aggiungere `report.url` =
   `http://localhost:<porta>`. Prova: stampare un verbale di collaudo e controllare che abbia logo e testo.
2. **Dati dell'azienda.** *Impostazioni › Aziende › SC FORNITURE OSPEDALIERE S.R.L.*: logo, indirizzo, partita IVA
   ed e-mail escono nell'intestazione di ogni stampa.
3. **Conti bancari dell'azienda.** *Contabilità › Configurazione › Registri*, scheda del registro di banca: il conto.
   La fattura stampa il conto della fattura o, per le Ri.Ba., la banca ABI/CAB del cliente.
4. **Referenti.** *Vendite › Configurazione › Team di vendita*: nome e telefono (campo Note) del referente escono
   nel preventivo come «Ns. referente».

Nient'altro da configurare: le stampe sono già legate ai documenti.

## 6. Diritti

Chi può aprire un documento può stamparlo: il modulo non aggiunge diritti.

| Stampa | Chi la usa |
|---|---|
| Fattura | Contabilità / Fatturazione |
| Preventivo / Ordine | Vendite / Utente |
| Ordine fornitore, Richiesta di preventivo | Acquisti / Utente |
| DDT, verbale, cartellini | Magazzino / Utente |
| Ordine di lavoro, rapporto tecnico | tecnici (Magazzino / Utente + Assistenza sul campo / Dispatcher) |

Prova del 02/12 da browser con 4 utenti reali (vendite, acquisti/magazzino, tecnico, amministrazione): 11 stampe su
11 rispondono con un PDF uguale a quello reso da shell.

## 7. Prova dopo l'installazione

1. *Contabilità › Clienti › Fatture*, aprire PA/2026/0244, ⚙ › **Fattura** (unica stampa, senza sottomenu):
   «COPIA FATTURA - ORIGINALE EMESSO ELETTRONICAMENTE» in testa e la nota della scissione dei pagamenti.
2. *Vendite › Ordini › Ordini*, aprire un ordine, ⚙ › **Stampa › Preventivo / Ordine**: una sola voce, non due.
3. *Magazzino › Operazioni › DdT*, aprire RT16220, ⚙ › **Stampa › DdT**: DDT con la causale «Spedizione Ordini» e il rapporto RT16220 come riferimento.
4. Dalla consegna OUT/29352, ⚙ › **Stampa › Verbale di Collaudo**: logo e testo presenti (prova del §5.1).
   Il carattere è DejaVu Sans Condensed (nelle proprietà del PDF: «FODejaVuSansCondensed»).
5. Da un arrivo con etichette, ⚙ › **Stampa › Stampa Etichetta Verde**: un'etichetta per pezzo più una vuota
   in fondo, come la 6.1 (ingresso IN/13058 del 2026: 21 pagine).
6. Dalla riparazione 26/0413, ⚙ › **Ordine di Lavoro**: il rapporto RT/16220 dentro.

**Disinstallare.** *Applicazioni › SC Forniture Ospedaliere - Prints › Disinstalla*. Tornano nel menu le stampe
standard di Odoo (le 4 tolte riappaiono con il `-u` dei moduli che le definiscono: `account`, `sale`,
`sale_pdf_quote_builder`); si perde il segno S/P dei movimenti. Nessun dato contabile cambia.

## 8. Punti da decidere con il cliente

1. **Vettore sul DDT**: la 6.1 stampava il nome del metodo (TNT, BARTOLINI, DHL), il 19 la ragione sociale del
   vettore (FEDEX EXPRESS ITALY, BRT S.P.A., DHL EXPRESS ITALY). Raccomandato tenere la ragione sociale.
2. **Totali di preventivi e ordini fornitore**: il 19 arrotonda il totale, la 6.1 sommava i subtotali arrotondati
   (al massimo 0,05 € su 1.198 ordini storici). Raccomandato tenere il 19, che torna con la fattura.

Decisi da Carlo il 02/12/2026 e già fatti nella 19.0.1.0.1: l'etichetta verde stampa l'etichetta vuota finale come
la 6.1; Tahoma (licenza Microsoft) è tolto dal modulo e il verbale di collaudo usa DejaVu Sans Condensed, che ha le
larghezze di Tahoma (dy medio sui 5 verbali del collaudo 0,97 → 0,63 punti; due parole in maiuscolo restano sulla
riga invece di andare a capo, stesse pagine).
