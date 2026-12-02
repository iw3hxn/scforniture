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
