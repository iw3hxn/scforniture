# SC Forniture Ospedaliere — Base: guida di installazione

Modulo `fornitureospedaliere_base`, versione 19.0.1.1.0, Odoo 19 Community + OCA. Guida del 02/12/2026, scritta
sul db `fornitureospedaliere19` (copia locale con lo storico 6.1 migrato); la serie «/A» con i tipi d'ordine
(19.0.1.1.0) è provata sul db `fornitureospedaliere19_travaso4`. Le schermate sono prese da utenti reali
non amministratori (Simona Virgili, vendite; Sandro Ancona, tecnico; Ilaria Mattetti, amministrazione).

## 1. Cosa fa

Il modulo porta in Odoo 19 i dati e i campi che la 6.1 (`repair_center`, `profile_sc`) usava ogni giorno e che
Odoo standard non ha. Non aggiunge menu né app: estende le schede che già ci sono.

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
| **Fatturazione dai DDT** | i clienti si fatturano dai DDT (`l10n_it_delivery_note`), come in 6.1: un ordine chiuso in 6.1 il cui DDT era ancora «da fatturare» torna fatturabile dal bottone **Crea fattura** del DDT (§5.7) |

![La riparazione con i campi del modulo](img/riparazione.png)

![La scheda «Richiesta» della riparazione](img/riparazione_richiesta.png)

![Il rapporto tecnico: ore, viaggio, guasto](img/rapporto.png)

![La macchina, con matricola, inventario e il bottone Riparazioni](img/attrezzatura.png)

## 2. Cosa non fa

- Non crea gruppi né regole di accesso: i diritti sono quelli delle app standard (§6).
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
| `l10n-italy` | `l10n_it_delivery_note`, `l10n_it_abicab`, `l10n_it_vat_registries`, `l10n_it_account_vat_period_end_settlement`, `l10n_it_riba_oca` (oggi dalla PR OCA #5090, in `fornitureospedaliere/oca_pr`) |
| `brand`, `product-attribute` | `product_brand`, `product_manufacturer` |
| `sign`, `server-*`, `web`, `queue`, `account-*`, `bank-payment`, `reporting-engine`, `sale-workflow`, `purchase-workflow`, `stock-logistics-workflow`, `delivery-carrier`, `partner-contact` | dipendenze dei moduli sopra |

Moduli del core che il modulo richiede: `sale_management`, `purchase`, `repair`, `stock`. L'elenco esatto è in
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
- **DDT: uno solo, quello di `l10n_it_delivery_note`.** Il modulo OCA 19.0 dipende dal modulo del core
  `l10n_it_stock_ddt` (che è anche `auto_install`): non si può disinstallare senza togliere i DDT OCA. Il modulo OCA
  ne nasconde numero, stampa e campo in fattura e non lo esporta nell'XML; l'unico effetto rimasto, un secondo
  numero nascosto «WH/OUT/DDT» preso a ogni consegna validata, lo spegne l'ETL togliendo quella sequenza dal tipo
  di operazione Consegne (§5.7).

**Cosa cambia per chi lavora**: sulle schede elencate compaiono i campi della 6.1. Dalla 19.0.1.1.0 il preventivo
ha il campo **Tipo** (il negozio della 6.1), che decide team e numero: tipo Assistenza `26/0185/A` e seguenti, tipi
Vendite e Me.Pa. `2026/0909/V`; il tipo proposto è Vendite. **Crea preventivo** da una riparazione dà il tipo
Assistenza e il numero della riparazione. Su un db senza ETL c'è solo il tipo OCA «Normal Order» e la numerazione
resta quella standard. Il nome «Macchina» sostituisce «Attrezzatura» nei campi del modulo; i menu OCA restano «Attrezzature».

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
6. **Posizioni fiscali create dalla 6.1**: collegate alle imposte 19 dallo step `settings` dell'ETL (decisione di
   Carlo del 02/12/2026; dettaglio in `mappa_61_19.md` §7).
