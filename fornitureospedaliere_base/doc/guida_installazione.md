# SC Forniture Ospedaliere — Base: guida di installazione

Modulo `fornitureospedaliere_base`, versione 19.0.1.3.0, Odoo 19 Community + OCA. Guida del 02/12/2026, aggiornata il
03/12/2026 per la chiusura d'esercizio (19.0.1.3.0, provata sul db `fornitureospedaliere19_travaso7`), scritta
sul db `fornitureospedaliere19` (copia locale con lo storico 6.1 migrato); la serie «/A» con i tipi d'ordine
(19.0.1.1.0) e i flussi della 19.0.1.2.0 (approvazione, richieste d'acquisto, rotte, storico prezzi) sono provati sul
db `fornitureospedaliere19_travaso4`. Le schermate sono prese da utenti reali
non amministratori (Simona Virgili e Sabrina Isidori, vendite; Roberto Screpanti, responsabile; Elena Granatelli,
acquisti; Sandro Ancona, tecnico; Ilaria Mattetti, amministrazione).

## 1. Cosa fa

Il modulo porta in Odoo 19 i dati e i campi che la 6.1 (`repair_center`, `profile_sc`) usava ogni giorno e che
Odoo standard non ha. Estende le schede che già ci sono; l'unico menu nuovo è *Vendite › Prodotti › Storico prezzi*.

| Dove | Cosa aggiunge |
|---|---|
| **Riparazione** (`repair.order`) | macchina e luogo dell'intervento (presidio/reparto), tipi di intervento, motivazioni di ritardo, fine riparazione e giorni lavorativi, ore totali delle visite, contratto e tipo contratto, stato OpenERP 6.1; scheda **Richiesta** con guasto segnalato, ordine del cliente (riferimento, numero ordine informatizzato, CIG, codice convenzione), contatto e note di fatturazione; bottone **Visite** |
| **Rapporto tecnico** (`fsm.order`) | riparazione e data visita; scheda **Rapporto tecnico** con ore cliente / laboratorio / viaggio, km, durata e zona di trasferta, ricerca guasto, guasto riscontrato, verifica funzionale, prodotti usati e rigenerati |
| **Macchina** (`fsm.equipment`) | matricola, numero inventario, codice interno, modello, data di collaudo, fine garanzia, fornitore; bottone **Riparazioni**; ricerca per matricola e numero inventario |
| **Cliente / fornitore** (`res.partner`) | codice cliente e codice fornitore 6.1, fax, Codice Univoco, codice IPA, banca aziendale, banca Ri.Ba. (ABI/CAB), Ns. referente |
| **Ordine di vendita** | codice commessa convenzione, giorni consegna, data di conferma 6.1, referente, contatto; su riga: sconto digitato (es. «10+5»), opzione di preventivo, omaggio, fornitore preferito, costo 6.1 |
| **Tipi d'ordine e numerazione «/A»** | i negozi 6.1 (Vendite, Me.Pa., Assistenza) sono **tipi d'ordine** del modulo OCA `sale_order_type`: il tipo dà team e numerazione. Il modulo porta la sequenza «Sales Order Assistance» (`26/0185/A`, azzerata ogni anno come in 6.1), usata dal tipo Assistenza, e il campo **Tipo d'ordine delle riparazioni** sull'azienda: un ordine creato da una riparazione prende quel tipo e il numero della riparazione, come in 6.1 |
| **Ordine fornitore** | vettore, condizione di trasporto, canale, approvatore; su riga lo sconto digitato |
| **Fattura** (righe) | origine 6.1, nota di riga, sconto digitato, riparazione |
| **Picking / DDT** | CIG, CUP, causale, indirizzo cliente stampato sul DDT; nota del movimento |
| **Approvazione del preventivo** (dalla 19.0.1.2.0) | i tre gruppi di revisori della 6.1 (`sale_order_confirm`): **Vendite: validazione tecnica**, **del responsabile**, **ordine cliente**, usati dalle regole di approvazione del modulo OCA `sale_tier_validation`. Le regole le crea l'ETL (step `flows`), perché puntano ai tipi d'ordine migrati (§5.8) |
| **Richieste d'acquisto dall'ordine** (dalla 19.0.1.2.0) | alla conferma di un ordine, i prodotti «acquista su ordine» generano una richiesta d'acquisto (OCA `purchase_request`) già approvata, una per ordine, con il **fornitore preferito** della riga (in 6.1 `sale_direct_buy`) e il cliente sulla riga; bottone **Richieste d'acquisto** sull'ordine |
| **Storico prezzi** (dalla 19.0.1.2.0) | ogni variazione del prezzo di vendita o del costo di un prodotto, con data e utente (in 6.1 `product_price_history`, 499.119 righe migrate); bottone **Storico prezzi** sul prodotto per i responsabili |
| **Chiusura d'esercizio** (dalla 19.0.1.3.0) | un anno chiuso da Odoo con il modello «Chiusura esercizio (come 6.1)» (modulo OCA `account_fiscal_year_closing`) riconcilia la chiusura con la riapertura per conto e per partner, come negli anni chiusi in 6.1: niente resta nelle partite aperte, e ogni cliente e fornitore ha il suo abbinamento (§5.10) |
| **Report con l'anno chiuso** (dalla 19.0.1.3.0, modulo `account_financial_report_exclude_closing`) | opzione **Escludi le scritture di chiusura**, attiva di default, in Bilancio di verifica, Resoconto bilancio contabile (stato patrimoniale e conto economico), Mastro, Partite aperte e Scadenzario: un anno chiuso mostra i suoi saldi, come in 6.1 dove si lasciava fuori il periodo di chiusura. Senza l'opzione il 2024 si legge a zero |
| **Fatturazione dai DDT** | i clienti si fatturano dai DDT (`l10n_it_delivery_note`), come in 6.1: un ordine chiuso in 6.1 il cui DDT era ancora «da fatturare» torna fatturabile dal bottone **Crea fattura** del DDT (§5.7) |

![La riparazione con i campi del modulo](img/riparazione.png)

![La scheda «Richiesta» della riparazione](img/riparazione_richiesta.png)

![Il rapporto tecnico: ore, viaggio, guasto](img/rapporto.png)

![La macchina, con matricola, inventario e il bottone Riparazioni](img/attrezzatura.png)

![Conferma rifiutata: serve l'approvazione «Validazione ordine cliente»](img/ordine_approvazione_richiesta.png)

![Il preventivo approvato dal responsabile](img/ordine_approvato.png)

![L'ordine confermato con la sua richiesta d'acquisto](img/ordine_richiesta_acquisto.png)

![Dalla richiesta all'ordine fornitore: il fornitore è quello della riga](img/richiesta_crea_rdp.png)

![Lo storico prezzi di un prodotto](img/storico_prezzi.png)

![Lo stato patrimoniale 2024 con «Escludi le scritture di chiusura»](img/bilancio_escludi_chiusure.png)

## 2. Cosa non fa

- Non crea regole di accesso: oltre ai tre gruppi di revisori e alla lettura dello storico prezzi, i diritti sono
  quelli delle app standard (§6).
- Non crea le regole di approvazione né le rotte dei prodotti: sono dati della migrazione (step `flows`, §5.8 e §5.9).
- Non porta le 17.530 richieste d'acquisto della 6.1 (§8).
- Non stampa: le stampe 6.1 sono nel modulo `fornitureospedaliere_report`, con la sua guida.
- Non migra dati: l'ETL è `fornitureospedaliere/migration/run.py` e gira una volta, al travaso.
- Non chiama più «<riparazione> Consuntivo» gli ordini nati dalle riparazioni: è un punto aperto (§8).
- Non crea la prima visita dalla riparazione: il bottone **Visite** compare quando la riparazione ne ha almeno una
  (§5.4).

## 3. Prerequisiti

**Odoo 19 Community** e questi repository OCA, ramo 19.0, nell'`addons_path`:

| Repository | Moduli usati |
|---|---|
| `field-service` | `fieldservice`, `fieldservice_repair`, `fieldservice_agreement`, `fieldservice_stock`, `fieldservice_equipment_stock`, `fieldservice_sale`, `fieldservice_sign`, `fieldservice_timesheet` |
| `agreement` | `agreement` |
| `sale-workflow` | `sale_order_type` (i negozi 6.1) |
| `tier-validation` | `base_tier_validation`, `sale_tier_validation` (approvazione del preventivo; repository da aggiungere all'`addons_path`) |
| `purchase-workflow` | `purchase_request` (richieste d'acquisto) |
| `account-closing` | `account_fiscal_year_closing` (chiusura d'esercizio) |
| `account-financial-reporting` | `account_financial_report` (bilancio di verifica, mastro, partite aperte) |
| `fornitureospedaliere` (questo repository) | `account_financial_report_exclude_closing` (l'opzione dei report, modulo generico, senza nulla del cliente) |
| `l10n-italy` | `l10n_it_financial_statements_report` (stato patrimoniale e conto economico), `l10n_it_delivery_note`, `l10n_it_abicab`, `l10n_it_vat_registries`, `l10n_it_account_vat_period_end_settlement`, `l10n_it_riba_oca` (oggi dalla PR OCA #5090, in `fornitureospedaliere/oca_pr`) |
| `brand`, `product-attribute` | `product_brand`, `product_manufacturer` |
| `sign`, `server-*`, `web`, `queue`, `account-*`, `bank-payment`, `reporting-engine`, `sale-workflow`, `purchase-workflow`, `stock-logistics-workflow`, `delivery-carrier`, `partner-contact` | dipendenze dei moduli sopra |

Moduli del core che il modulo richiede: `sale_management`, `sale_stock`, `purchase`, `repair`, `stock`. L'elenco esatto è in
`etc/odoo_fornitureospedaliere.conf`.

## 4. Installazione

```bash
./odoo/odoo-bin -c etc/odoo_fornitureospedaliere.conf -d <db> -i fornitureospedaliere_base --stop-after-init --no-http
```

Sul db di lavoro gli aggiornamenti si fanno con il lock, perché l'ETL e le prove girano sullo stesso db:

```bash
flock <scratchpad>/fo19_upgrade.lock ./odoo/odoo-bin -c etc/odoo_fornitureospedaliere.conf -d fornitureospedaliere19 \
    -u fornitureospedaliere_base --stop-after-init --no-http
```

**Cosa crea o riscrive l'installazione**

- Campi nuovi sulle tabelle elencate al §1 (colonne vuote su un db nuovo; sul db migrato le riempie l'ETL).
- Viste ereditate di riparazione, rapporto, macchina, partner, vendite, acquisti, picking e fatture: aggiungono
  campi e una scheda, non tolgono niente dello standard.
- Installa a catena le dipendenze: Assistenza sul campo con riparazioni e contratti, Riparazioni, Vendite,
  Acquisti, DDT. Su un db che non le ha, chi lavora vede le app nuove.
- Nessun gruppo, nessuna regola. Un solo dato: la sequenza «Sales Order Assistance» (codice
  `sale.order.assistance`, `%(range_y)s/` + 4 cifre + `/A`, senza buchi, per anno), in `noupdate`: un `-u` non
  tocca il contatore. Il prossimo numero lo mette lo step `access` dell'ETL leggendo la 6.1 (`ir_sequence_065`).
- Dalla 19.0.1.1.0 installa `sale_order_type` (tipo d'ordine su preventivi e fatture, obbligatorio per azienda).
  L'aggiornamento da 19.0.1.0.x crea un tipo per ogni team che aveva una **Numerazione preventivi** (sul db
  migrato: «Assistenza») e lo mette come tipo delle riparazioni; i vecchi campi restano nel db, non più usati.
- Dalla 19.0.1.2.0 installa `sale_tier_validation` (con `base_tier_validation`) e `purchase_request`, e crea i tre
  gruppi di revisori, il modello **Storico prezzi** (solo lettura per Vendite / Amministratore e Acquisti /
  Amministratore) e il campo **Riga ordine di vendita** sulle righe delle richieste d'acquisto. Nessuna regola di
  approvazione e nessuna rotta: sono dello step `flows` dell'ETL.
- **DDT: uno solo, quello di `l10n_it_delivery_note`.** Il modulo OCA 19.0 dipende dal modulo del core
  `l10n_it_stock_ddt` (che è anche `auto_install`): non si può disinstallare senza togliere i DDT OCA. Il modulo OCA
  ne nasconde numero, stampa e campo in fattura e non lo esporta nell'XML; l'unico effetto rimasto, un secondo
  numero nascosto «WH/OUT/DDT» preso a ogni consegna validata, lo spegne l'ETL togliendo quella sequenza dal tipo
  di operazione Consegne (§5.7).

- Dalla 19.0.1.3.0 dipende da `account_fiscal_year_closing`, `l10n_it_financial_statements_report` (già installati
  sul db migrato) e dal modulo nuovo `account_financial_report_exclude_closing`, che l'aggiornamento installa:
  aggiunge il campo **Escludi le scritture di chiusura** ai report e una vista ereditata per ciascuno dei cinque
  wizard. Nessun dato, nessun gruppo, nessuna regola. Comando, sul db di lavoro:

  ```bash
  flock /tmp/fo19_upgrade.lock ./odoo/odoo-bin -c etc/odoo_fornitureospedaliere.conf -d <db> \
      -i account_financial_report_exclude_closing -u fornitureospedaliere_base --stop-after-init --no-http
  ```

  Poi va riavviato il server che serve il db, perché carichi il codice nuovo.

**Cosa cambia per chi lavora**: sulle schede elencate compaiono i campi della 6.1. Dalla 19.0.1.1.0 il preventivo
ha il campo **Tipo** (il negozio della 6.1), che decide team e numero: tipo Assistenza `26/0185/A` e seguenti, tipi
Vendite e Me.Pa. `2026/0909/V`; il tipo proposto è Vendite. **Crea preventivo** da una riparazione dà il tipo
Assistenza e il numero della riparazione. Su un db senza ETL c'è solo il tipo OCA «Normal Order» e la numerazione
resta quella standard.

Dalla 19.0.1.2.0, sul db migrato (con lo step `flows`):

- **chi vende Vendite e Me.Pa.** non conferma più direttamente: **Conferma** risponde «Quest'azione deve essere
  approvata… Validazione ordine cliente». Si preme **Richiedi validazione**, il responsabile (rscrepanti,
  mcvirgili) preme **Valida**, poi **Conferma**. È il passo «Confirm by Customer» della 6.1, che c'era su tutti gli
  ordini confermati di Vendite (6.785 su 6.928) e Me.Pa. (239 su 239). L'Assistenza conferma come prima;
- **alla conferma** dei prodotti «acquista su ordine» nasce una richiesta d'acquisto approvata, con la quantità che
  manca a magazzino (prima prende dallo stock, come la 6.1);
- **chi compra** (gli 8 utenti Acquisti) trova le richieste in *Acquisti › Ordini › Righe richieste di acquisto*,
  con cliente e fornitore, e le trasforma in ordini fornitore;
- **una riparazione** con ricambi «acquista su ordine» genera anch'essa una richiesta d'acquisto, in bozza (§8);
- **i responsabili** vedono il bottone **Storico prezzi** sul prodotto; gli altri no. Il nome «Macchina» sostituisce «Attrezzatura» nei campi del modulo; i menu OCA restano «Attrezzature».

Dalla 19.0.1.3.0, per chi fa la contabilità (Contabilità / Amministratore e chi legge i report):

- **i report OCA** (*Contabilità › Rendicontazione › Rendiconti OCA*) si aprono con **Escludi le scritture di
  chiusura** spuntato: il bilancio di verifica al 31/12/2024 mostra 158 conti con saldo invece di 4, lo stato
  patrimoniale 2024 attività 1.531.264,37 € e passività 1.400.337,70 € invece di 32,89 € e 32,89 €. Chi vuole il
  saldo dopo la chiusura toglie la spunta. Il Libro giornale e i registri IVA non cambiano;
- **una chiusura registrata da Odoo** riconcilia chiusura e riapertura cliente per cliente e fornitore per
  fornitore (per il 2025, provato senza salvare: 202 abbinamenti da due righe, invece di 5 abbinamenti di cui uno da
  210 righe di partner diversi).

## 5. Configurazione, passo per passo

Le voci di **Impostazioni** le fa un amministratore (gruppo «Amministrazione: Impostazioni»). Le altre le fa un
responsabile dell'app.

1. **Mostrare le macchine nel menu.** *Impostazioni › Assistenza sul campo › Gestisci attrezzatura*: attivare e
   salvare. Senza, nessun utente vede il menu *Assistenza sul campo › Dati principali › Attrezzature* e le 8.114
   macchine migrate si trovano solo dalla riparazione. Fatto sul db `fornitureospedaliere19` il 02/12/2026 alle
   00:23: ora i 26 utenti interni attivi hanno il gruppo.
2. **Lingua e fuso.** Ogni utente in *Preferenze*: lingua Italiano, fuso Europe/Rome (lo step `access` dell'ETL li
   ha già messi ai 28 utenti migrati).
3. **Referenti.** *Vendite › Configurazione › Team di vendita*: un team per ogni referente della 6.1 («Ns.
   referente»), con il telefono nel campo Note, che la stampa riporta. I 14 referenti 6.1 sono già creati.
4. **Prima visita di una riparazione.** *Assistenza sul campo › Operazioni › Tutti gli ordini › Nuovo*, scegliere
   la **Riparazione**, poi luogo e tecnico. Dalla seconda visita in poi si usa il bottone **Visite** della
   riparazione, che compila da solo riparazione, luogo, macchina e contratto.
5. **Tipi d'ordine e serie «/A»** (li fa lo step `access` dell'ETL; a mano, da un responsabile vendite):
   - *Vendite › Configurazione › Tipi di ordine di vendita*: un tipo per negozio 6.1. **Vendite** e **Me.Pa.** con
     sequenza «Sales Order» (`2026/0909/V`), **Assistenza** con «Sales Order Assistance» (`26/0185/A`); ognuno con
     il suo team e il magazzino. Listino e termini di pagamento restano vuoti: in 6.1 l'ordine prendeva quelli del
     cliente (listino 97 su 15.385 ordini), sul tipo sovrascriverebbero quelli del cliente. Il tipo OCA «Normal
     Order» è archiviato, così un preventivo nuovo propone **Vendite**;
   - *Impostazioni › Utenti e aziende › Aziende › <azienda>*: **Tipo d'ordine delle riparazioni** = «Assistenza»
     (in 6.1 «Negozio» delle riparazioni);
   - il prossimo numero: *Impostazioni › Tecnico › Sequenze › Sales Order Assistance*, riga dell'anno, «Numero
     successivo» (oggi 185).
6. **Codici sul cliente.** *Contatti › <cliente> › Vendite e acquisti*: codice cliente, codice fornitore, Ns.
   referente, banca aziendale e banca Ri.Ba.; Codice Univoco e IPA nella sezione fatturazione elettronica.
7. **Fatturazione dai DDT** (la fa lo step `pickings` dell'ETL; a mano, da un amministratore):
   - i **beni** si fatturano sulle quantità consegnate: *Magazzino › Prodotti › Prodotti › <prodotto> › Vendite*, «Politica
     di fatturazione» = **Quantità consegnate**. Il DDT rifiuta **Crea fattura** se una riga ha un prodotto
     fatturato sulle quantità ordinate. Sul db migrato: 20.311 beni passati a «consegnate», i 130 servizi restano
     sulle «ordinate» (le spese amministrative, il trasporto, la manodopera si fatturano con il primo DDT). Un
     prodotto nuovo nasce già su «consegnate» (valore predefinito);
   - *Magazzino › Configurazione › Gestione magazzino › Tipi di operazioni › Consegne*: nessuna sequenza DDT del
     core (campo tecnico `l10n_it_ddt_sequence_id`, visibile solo in modalità sviluppatore; sequenza «WH/OUT/DDT»
     archiviata), così una consegna validata non prende il secondo numero del core;
   - la numerazione dei DDT è quella del tipo DDT «In uscita» (*Magazzino › Configurazione › Gestione magazzino › Tipi DdT*), che
     continua la 6.1 (prossimo `0745/2026`).

   **Come si fattura.** *Magazzino › Operazioni › DdT*, filtro **Da fatturare**, aprire il DDT, **Crea fattura**:
   nasce la fattura in bozza dell'ordine, con le righe consegnate e i servizi dell'ordine; il DDT passa a
   **Fatturate** e la fattura compare nella scheda **Fatture** del DDT. Più DDT insieme: selezionarli nella lista,
   *Azioni › Crea fatture*, con la data fattura. Gli ordini dell'Assistenza (in 6.1 fatturati dall'ordine) si
   possono ancora fatturare da *Vendite › Da fatturare*.

![I DDT da fatturare](img/ddt_da_fatturare.png)

![Il DDT dopo «Crea fattura»](img/ddt_fatturato.png)

![I campi 6.1 sulla scheda del cliente](img/cliente_vendite_acquisti.png)

8. **Approvazione del preventivo** (la fa lo step `flows` dell'ETL; a mano, da un amministratore):
   *Impostazioni › Tecnico › Livelli di Approvazione › Definizione livello* (modalità sviluppatore), tre regole
   sul modello Ordine di vendita, revisore un gruppo, approvazione in sequenza:
   - **Validazione ordine cliente**, attiva, gruppo «Vendite: validazione ordine cliente», dominio `type_id` in
     Vendite e Me.Pa.;
   - **Validazione tecnica**, spenta, gruppo «Vendite: validazione tecnica» (in 6.1 serviva se una riga non aveva
     prodotto, con l'interruttore aziendale spento);
   - **Validazione del responsabile**, spenta, gruppo «Vendite: validazione del responsabile» (in 6.1 interruttore
     aziendale spento, soglie di sconto e margine mai impostate).

   I gruppi: *Impostazioni › Utenti › <utente> › Diritti extra*. Sul db migrato «validazione ordine cliente» =
   rscrepanti (6.1 «Verify Manager») e mcvirgili (Vendite / Amministratore).
9. **Rotte dei prodotti** (le fa lo step `flows`; a mano, da un responsabile di Magazzino):
   - *Magazzino › Configurazione › Impostazioni › Percorsi multi-fase* attivo, poi *Magazzino › Configurazione ›
     Percorsi*: «Rifornimento su ordine (MTO)» non archiviato e la sua regola del magazzino con «Metodo di
     approvvigionamento» = **Preleva dalle scorte, se non disponibili attiva un'altra regola**;
   - sul prodotto, scheda **Magazzino**: **Acquisto** + **Rifornimento su ordine (MTO)** per i 19.944 beni 6.1
     «acquista su ordine», con **Richiesta d'acquisto** spuntato nella scheda **Acquisto**; **Produzione** per i
     363 kit 6.1 «produrre»;
   - *Impostazioni › Utenti*: gli utenti Acquisti hanno **Responsabile richiesta di acquisto**, i venditori
     **Utente richiesta di acquisto**.

10. **Chiudere un anno da Odoo (per esempio il 2026)**, come Contabilità / Amministratore (sul db migrato
    egranatelli).
    1. Prima: tutte le registrazioni del 2026 confermate. Il modello controlla le bozze («Controllare registrazioni
       bozza»): se ce n'è una, **Calcolare** si ferma con l'elenco (ID e data) delle registrazioni in bozza.
    2. *Contabilità › Contabilità › Chiusure anno fiscale › Nuovo*.
    3. **Anno** = 2026: **Dalla data** 01/01/2026, **Alla data** 31/12/2026 e **Data apertura** 01/01/2027 si
       compilano da soli.
    4. **Modello chiusura** = «Chiusura esercizio (come 6.1)». Compaiono le quattro righe di **Configurazione
       registrazioni**, ognuna con il suo registro: C-EC «Perdite e profitti» (i conti economici su 9900050005
       PROFITTI E PERDITE), UT-PE «Perdite e profitti netti» (9900050005 su 2800450005 UTILE DI ESERCIZIO), CHIU
       «Chiusura anno fiscale» (lo stato patrimoniale a zero, clienti e fornitori partita per partita) e OPEJ
       «Apertura anno fiscale» (la riapertura al 01/01/2027).
    5. **Calcolare**: lo stato diventa **Processata**. **Mostrare registrazioni** apre le quattro registrazioni in
       bozza per controllarle; **Ricalcolare** le rifà se nel frattempo è cambiato qualcosa.
    6. **Confermare e registrare**: lo stato diventa **Registrata**, le quattro registrazioni sono confermate e la
       chiusura è riconciliata con la riapertura per conto e partner: le righe CHIU e OPEJ dei clienti, dei
       fornitori e degli altri conti riconciliabili non compaiono nelle partite aperte, nello scadenzario né in
       *Contabilità › Riconciliazione*.
    7. Dopo: i report del 2026 con **Escludi le scritture di chiusura** spuntato mostrano i saldi dell'anno; il
       2027 parte dalla riapertura. Per annullare: **Annulla** sulla chiusura (toglie le riconciliazioni e
       cancella le quattro registrazioni), poi **Bozza**.

    Provato senza salvare sul db `fornitureospedaliere19_travaso7` il 03/12/2026 sul 2025 (l'ultimo anno aperto),
    come egranatelli: C-EC 107 righe, UT-PE 2, CHIU e OPEJ 268 ciascuna; 404 righe riconciliabili, 0 aperte, 202
    abbinamenti da un solo partner.

## 6. Diritti

Il modulo non ne aggiunge: ogni campo segue i diritti del documento su cui sta.

| Chi | Vede | Modifica |
|---|---|---|
| Vendite / Utente | ordini, clienti, campi di vendita | ordini propri o tutti, secondo il gruppo |
| Magazzino / Utente | riparazioni (in Odoo 19 la riparazione si apre solo con questo gruppo), picking e DDT | riparazioni, picking |
| Assistenza sul campo / Dispatcher | rapporti tecnici, macchine (con il passo 1) | rapporti tecnici |
| Vendite / Amministratore | tipi d'ordine | tipi d'ordine (Vendite / Utente li legge e li sceglie) |
| Amministrazione: Impostazioni | azienda, sequenze | **Tipo d'ordine delle riparazioni**, sequenza |
| Contabilità / Fatturazione | fatture e righe con origine, nota, sconto, riparazione | fatture in bozza |
| Vendite / Utente | le richieste d'acquisto dei propri ordini (con «Utente richiesta di acquisto») | chiede l'approvazione del preventivo |
| Vendite: validazione ordine cliente | i preventivi da approvare | **Valida** / **Rifiuta** |
| Acquisti / Utente con «Responsabile richiesta di acquisto» | tutte le richieste d'acquisto | **Crea RdP** dalle righe |
| Vendite / Amministratore, Acquisti / Amministratore | **Storico prezzi** del prodotto e il menu *Vendite › Prodotti › Storico prezzi* | niente: lo storico è in sola lettura, lo scrive Odoo a ogni variazione |
| Contabilità / Amministratore | **Chiusure anno fiscale** e i loro modelli | **Calcolare**, **Confermare e registrare**, **Annulla** (i diritti sono del modulo OCA, solo per questo gruppo) |
| «Mostrare funzionalità contabili - Sola lettura» e superiori | i report OCA con **Escludi le scritture di chiusura** | l'opzione nel wizard, per la sola stampa |
| Contabilità / Fatturazione (con Magazzino / Utente) | DDT da fatturare | **Crea fattura** sul DDT e *Azioni › Crea fatture* (il bottone è del solo gruppo Fatturazione) |

Lo step `access` dell'ETL ha dato ai tecnici 6.1 (Repair/User) Magazzino/Utente, Assistenza sul campo/Dispatcher e
Contratti/Utente.

## 7. Prova dopo l'installazione

1. Come utente vendite: *Vendite › Ordini › Ordini*, aprire un ordine: ci sono «Codice commessa convenzione» e
   «Giorni consegna».
2. Come tecnico: *Riparazioni › Ordini*, cercare la matricola di una macchina (es. «AR000296»), aprire la
   riparazione 26/0413: macchina, luogo, scheda **Richiesta**, bottone **Visite** con RT/16220.
3. Aprire RT/16220: scheda **Rapporto tecnico** con ore cliente 00:30.
4. *Assistenza sul campo › Dati principali › Attrezzature*: cercare per «Matricola» o «Numero inventario».
5. Come utente vendite: *Vendite › Ordini › Preventivi › Nuovo*, cliente, **Tipo** = **Assistenza** (il team
   diventa Assistenza), salvare: il numero è `26/0185/A`. Con **Tipo** = **Vendite** è `2026/0909/V`. Da una
   riparazione senza ordine, **Crea preventivo** dà il tipo Assistenza e il numero della riparazione (es.
   `26/0957`). Provato a schermo come sisidori sul db `fornitureospedaliere19_travaso4` il 02/12/2026:
   `26/0185/A` e `2026/0909/V`; listino e termini restano quelli del cliente. Gli ordini di prova sono stati
   cancellati e i contatori rimessi a 185 e 909.
6. Come utente vendite e fatturazione (provato come egranatelli sul db `fornitureospedaliere19_travaso4` il
   02/12/2026): *Magazzino › Operazioni › DdT*, filtro **Da fatturare**: 6 DDT (5 validati, 1 in bozza che va
   prima validato). Aprire `0740/2026` (ordine `2026/0857/V`), **Crea fattura**: fattura in bozza per
   POLIAMBULATORIO DELLE MUSE, 806,90 € imponibile come il DDT, DDT in **Fatturate**. Con `0717/2026` la fattura è
   96,00 €: 71,00 € del DDT più 25,00 € di spese amministrative dell'ordine. Le fatture di prova sono state
   cancellate e i DDT rimessi «da fatturare».

7. **Approvazione** (provata a schermo il 02/12/2026 sul db `fornitureospedaliere19_travaso4`): come sisidori,
   preventivo `2026/0909/V` di tipo Vendite, **Conferma**: rifiutata con «Validazione ordine cliente»;
   **Richiedi validazione**. Come rscrepanti, stesso preventivo, **Valida**: «L'operazione è stata validata».
   Come sisidori, **Conferma**: ordine di vendita, bottone **Richieste d'acquisto 1**.
8. **Richiesta → ordine fornitore**: la richiesta `PR00005` è **Approvato**, richiesta da Sabrina Isidori, 2 pezzi,
   fornitore «0731 GIUGLIANO DOMENICO» (quello della riga; il fornitore principale del prodotto è un altro). Come
   egranatelli, *Acquisti › Ordini › Righe richieste di acquisto*, selezionare la riga, *Azioni › Crea RdP*: il
   fornitore è già quello della riga, **Crea RdP** dà `PO0999/2026` in bozza.
9. **Storico prezzi**: come rscrepanti, prodotto «BANCO DI LAVORO 2 SCRIVANIA…», *Altro › Storico prezzi*: la riga
   6.1 del 23/09/2019 (costo da 1,00 a 660,00, Sabrina Isidori). Come sisidori il bottone non c'è.

10. **Report con l'anno chiuso** (provati a schermo come egranatelli sul db `fornitureospedaliere19_travaso7` il
    03/12/2026, su un server di prova): *Contabilità › Rendicontazione › Rendiconti OCA › Bilancio di verifica*,
    **Intervallo date** 2024, **Escludi le scritture di chiusura** spuntato (lo è già), **Visualizza**: 158 conti
    con saldo finale diverso da zero, 1400 CREDITI V/CLIENTI 708.009,91 €. Senza la spunta: 4 conti (i residui
    della 6.1 sotto), 1400 a 0,00 €. *Resoconto bilancio contabile*, **Tipo di rendiconto** Stato patrimoniale, 2024:
    attività 1.531.264,37 €, passività 1.400.337,70 €; conto economico 2024: utile 137.216,13 €. I saldi per conto
    sono quelli della 6.1 senza le scritture di chiusura: 351 conti 6.1 confrontati, 0 differenze (escluso
    2800450005, che nei report OCA porta gli utili degli anni prima). I saldi dei partner al 31/12/2024: crediti
    708.009,91 €, debiti 398.734,79 €; senza la spunta 0,00 €.

**Disinstallare.** *Applicazioni › SC Forniture Ospedaliere - Base › Disinstalla*. Si perdono le colonne del modulo
e quindi i dati 6.1 che portano (codici cliente, ore dei rapporti, matricole, ordine del cliente): su un db
migrato non va disinstallato. Disinstallare prima `fornitureospedaliere_report`, che dipende da questo modulo.

## 8. Punti da decidere con il cliente

1. **Serie «/A» e ordini nati dalle riparazioni** (decisione di Carlo del 02/12/2026, fatta nella 19.0.1.0.1). In
   6.1 la «/A» veniva dal negozio Assistenza (`sale_shop.sequence_id`): 1.331 ordini dal 2015 (200 nel 2026),
   **nessuno** creato da una riparazione. Gli ordini delle riparazioni prendevano il numero della riparazione
   («26/0957») e poi «26/0413 Consuntivo» (34.082 in tutto). In 19 è uguale: **Crea preventivo** della riparazione
   dà il numero della riparazione (tipo e team Assistenza), la «/A» resta ai preventivi diretti dell'Assistenza.
   Dalla 19.0.1.1.0 il negozio è il **Tipo** del preventivo (OCA `sale_order_type`): il tipo proposto è Vendite,
   per la «/A» va scelto **Assistenza** prima di salvare, come in 6.1 si sceglieva il negozio. Cambiare tipo su un
   preventivo in bozza lo rinumera (comportamento OCA). Tutti i 28.976 ordini migrati portano il tipo del loro
   negozio 6.1 (Vendite 9.855, Me.Pa. 441, Assistenza 18.680) e 11.676 fatture clienti quello dei loro ordini.
2. **Nome «Consuntivo»**: la 6.1 chiamava «26/0413 Consuntivo» il consuntivo della riparazione (771 nel 2026). In
   19 non c'è.
3. **Bottone per la prima visita**: oggi la prima visita si crea dal menu (§5.4). Si può mostrare il bottone
   **Visite** anche a zero visite: è una riga di vista.
4. **Team-referente nella scelta del canale**: i 14 team-persona compaiono anche come team di vendita.
5. **Macchine senza lotto**: la vista OCA `fieldservice_equipment_stock` rende obbligatorio «Nr. seriale» (lotto),
   e 5.494 macchine su 8.114 non l'hanno (4.330 con un prodotto non tracciato). Chi le modifica non riesce a
   salvare. Raccomandato: nel modulo, renderlo obbligatorio solo per i prodotti tracciati per lotto o seriale.
6. **Chi registra l'accettazione del cliente** (ipotesi da confermare). In 6.1 il bottone «Confirm by Customer» non
   aveva gruppo: lo premeva chi vendeva. In 19 lo fa il gruppo «Vendite: validazione ordine cliente» (oggi
   rscrepanti e mcvirgili). Per tornare alla 6.1 basta aggiungere i venditori al gruppo.
7. **Approvazioni tecnica e del responsabile**: spente come in 6.1 (0 ordini). Se servono, si accendono dalla
   definizione, con la soglia (sconto, margine) scritta nel dominio.
8. **Richieste d'acquisto della 6.1 non migrate**: 17.530, tutte in bozza, nessuna mai diventata ordine
   fornitore; delle 2.628 del 2025-26, 2.313 sono di ordini già chiusi. Restano leggibili nella 6.1.
9. **Richieste dalle riparazioni**: un ricambio «acquista su ordine» su una riparazione genera una richiesta in
   bozza, che va approvata dal responsabile Acquisti (le richieste degli ordini di vendita nascono approvate).
10. **Prodotti 6.1 «produrre» senza distinta**: 3 beni restano senza rotta (elenco in `etl_reports/flows_issues.tsv`);
   i 123 servizi «produrre» non hanno rotte in 19.
11. **Posizioni fiscali create dalla 6.1**: collegate alle imposte 19 dallo step `settings` dell'ETL (decisione di
   Carlo del 02/12/2026; dettaglio in `mappa_61_19.md` §7).
12. **Residui delle chiusure 6.1**: con **Escludi le scritture di chiusura** tolto, il 31/12/2024 non è a zero su
    quattro conti, che restano a saldo anche dopo le chiusure importate dalla 6.1: 2400150005 DENARO IN CASSA −32,89 € e 4000 DEBITI
    V/FORNITORI 32,89 €; 4100050005NONUSARE FATTURE DA RICEVERE −16.669,61 € e 5500050010 BILANCIO DI CHIUSURA
    16.669,61 €. Sono dati della 6.1, da guardare con chi tiene la contabilità.
13. **Stato patrimoniale e utile**: nello stato patrimoniale 2024 la differenza fra attività e passività
    (130.926,67 €) non è l'utile del conto economico (137.216,13 €): mancano 6.289,46 €, causa non ancora cercata.
    Il bilancio di verifica dello stesso anno torna conto per conto con la 6.1, quindi è da guardare nella
    classificazione dei conti del report `l10n_it_financial_statements_report`.
