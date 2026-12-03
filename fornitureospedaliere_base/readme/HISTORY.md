## 19.0.1.3.0 (2026-12-03)

### Features

- I report della contabilità hanno l'opzione «Escludi le scritture di chiusura», attiva: un anno chiuso mostra i
  suoi saldi nel bilancio di verifica, nello stato patrimoniale, nel conto economico e nei saldi dei partner, come
  in 6.1 dove si lasciava fuori il periodo di chiusura (modulo nuovo account_financial_report_exclude_closing).
  Dove: Contabilità > Rendicontazione > Rendiconti OCA > Bilancio di verifica, Resoconto bilancio contabile
  Come provarlo: bilancio di verifica 2024 con e senza la spunta: con la spunta i saldi, senza tutto a zero

### Bugfixes

- Chiudendo un anno da Odoo, la chiusura e la riapertura si riconciliano cliente per cliente e fornitore per
  fornitore, come negli anni chiusi in 6.1 (prima Odoo le abbinava per conto, con un solo abbinamento per tutti i
  clienti: togliere la riconciliazione a uno la toglieva a tutti).
  Dove: Contabilità > Contabilità > Chiusure anno fiscale
  Come provarlo: chiudere l'anno con il modello «Chiusura esercizio (come 6.1)», Calcolare, Confermare e registrare:
  in Riconciliazione non resta nessuna riga della chiusura

## 19.0.1.2.1 (2026-12-02)

### Features

- Le nuove revisioni di un preventivo si chiamano come in OpenERP 6.1: «2026/0561/V V.4», a partire da V.2.
  Dove: Vendite > Ordini > Preventivi > preventivo annullato > Nuova revisione preventivo
  Come provarlo: annullare un preventivo e premere Nuova revisione preventivo: il nuovo ha « V.2» in fondo al numero

### Bugfixes

- La «Validazione ordine cliente» la può dare ogni venditore, come in 6.1 (prima solo i responsabili).
- Lo storico prezzi del prodotto lo vede ogni utente interno, come in 6.1 (prima solo i responsabili).
- I venditori creano e modificano i kit della riga d'ordine senza il gruppo Responsabile produzione.

## 19.0.1.2.0 (2026-12-02)

### Features

- I preventivi di Vendite e Me.Pa. si confermano dopo l'approvazione «Validazione ordine cliente» (modulo OCA sale_tier_validation), come il passo «Confirm by Customer» della 6.1: chi vende preme Richiedi validazione, il responsabile Valida, poi si conferma. I preventivi in attesa del cliente in 6.1 hanno già la richiesta aperta. Le approvazioni tecnica e del responsabile ci sono, spente come in 6.1.
  Dove: Vendite > Ordini > Preventivi
  Come provarlo: confermare un preventivo di tipo Vendite: Odoo chiede l'approvazione; un utente del gruppo «Vendite: validazione ordine cliente» preme Valida
- Alla conferma di un ordine i prodotti acquistati su ordine generano una richiesta d'acquisto approvata (modulo OCA purchase_request), con la quantità che manca a magazzino, il fornitore preferito della riga e il cliente; chi compra la trasforma in ordine fornitore con Crea RdP.
  Dove: Vendite > Ordini > bottone Richieste d'acquisto; Acquisti > Ordini > Righe richieste di acquisto
  Come provarlo: confermare un ordine con un prodotto senza giacenza e un fornitore sulla riga: compare il bottone Richieste d'acquisto
- Storico prezzi del prodotto: ogni variazione del prezzo di vendita e del costo, con data e utente, comprese le 499.119 righe della 6.1. Lo vedono i responsabili di Vendite e Acquisti.
  Dove: prodotto > Altro > Storico prezzi; Vendite > Prodotti > Storico prezzi
  Come provarlo: cambiare il prezzo di vendita di un prodotto e aprire Storico prezzi

## 19.0.1.1.0 (2026-12-02)

### Features

- I negozi della 6.1 (Vendite, Me.Pa., Assistenza) diventano tipi d'ordine (modulo OCA sale_order_type): il campo Tipo del preventivo dà team e numero, Assistenza 26/0185/A, Vendite e Me.Pa. 2026/0909/V; un preventivo creato da una riparazione prende il tipo Assistenza e il numero della riparazione. Al posto della numerazione sul team e del team delle riparazioni sull'azienda, che l'aggiornamento converte in tipi.
  Dove: Vendite > Ordini > Preventivi; Vendite > Configurazione > Tipi di ordine di vendita
  Come provarlo: creare un preventivo, scegliere il Tipo Assistenza e salvare: il numero finisce con /A

## 19.0.1.0.1 (2026-12-02)

### Features

- Torna la serie «/A» dell'Assistenza: un preventivo nuovo del team Assistenza, o creato da una riparazione, prende il numero 26/0185/A e seguenti, che continuano la 6.1 e ripartono da 0001 ogni anno; gli altri ordini restano 2026/…/V.
  Dove: Vendite > Ordini > Preventivi; Riparazioni > Ordini > Crea preventivo
  Come provarlo: creare un preventivo con team Assistenza e salvare: il numero finisce con /A

## 19.0.1.0.0 (2026-12-02)

### Features

- Prima versione per Odoo 19: la riparazione ha macchina, luogo, scheda Richiesta (guasto, ordine del cliente, CIG) e il bottone Visite; il rapporto tecnico ha ore, viaggio e guasto; la macchina si cerca per matricola e numero inventario; il cliente porta codici, Codice Univoco, IPA, banche e referente della 6.1.
  Dove: Riparazioni > Ordini; Assistenza sul campo > Operazioni > Tutti gli ordini; Assistenza sul campo > Dati principali > Attrezzature
  Come provarlo: cercare una matricola in Riparazioni > Ordini, aprire la riparazione e il suo rapporto dal bottone Visite
