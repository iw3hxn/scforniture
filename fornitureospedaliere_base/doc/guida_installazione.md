# SC Forniture Ospedaliere — Base: guida di installazione

Modulo `fornitureospedaliere_base`, versione 19.0.1.0.1, Odoo 19 Community + OCA. Guida del 02/12/2026, scritta
sul db `fornitureospedaliere19` (copia locale con lo storico 6.1 migrato); la serie «/A» (19.0.1.0.1) è provata
sul db `fornitureospedaliere19_travaso3`. Le schermate sono prese da utenti reali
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
| **Numerazione «/A»** | sequenza «Sales Order Assistance» (`26/0185/A`, azzerata ogni anno come in 6.1); campo **Numerazione preventivi** sul team di vendita e **Team vendite delle riparazioni** sull'azienda: un ordine nuovo del team Assistenza prende il numero «/A»; un ordine creato da una riparazione prende il numero della riparazione, come in 6.1. Il **Team di vendita** sta in testata del preventivo, perché decide il numero al salvataggio |
| **Ordine fornitore** | vettore, condizione di trasporto, canale, approvatore; su riga lo sconto digitato |
| **Fattura** (righe) | origine 6.1, nota di riga, sconto digitato, riparazione |
| **Picking / DDT** | CIG, CUP, causale, indirizzo cliente stampato sul DDT; nota del movimento |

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

**Cosa cambia per chi lavora**: sulle schede elencate compaiono i campi della 6.1. Dalla 19.0.1.0.1, dopo lo step
`access`, chi crea un preventivo nel team Assistenza o con **Crea preventivo** da una riparazione riceve il numero
`26/0185/A` e seguenti; gli ordini dei team Vendite e Me.Pa. restano `2026/0909/V`. Su un db senza ETL i due campi
sono vuoti e non cambia niente. Il nome «Macchina» sostituisce «Attrezzatura» nei campi del modulo; i menu OCA restano «Attrezzature».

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
5. **Serie «/A» dell'Assistenza** (la fa lo step `access` dell'ETL; a mano, da amministratore):
   - *Vendite › Configurazione › Team di vendita › Assistenza*: **Numerazione preventivi** = «Sales Order
     Assistance»;
   - *Impostazioni › Utenti e aziende › Aziende › <azienda>*: **Team vendite delle riparazioni** = «Assistenza»
     (in 6.1 «Negozio» delle riparazioni);
   - il prossimo numero: *Impostazioni › Tecnico › Sequenze › Sales Order Assistance*, riga dell'anno, «Numero
     successivo» (oggi 185).
6. **Codici sul cliente.** *Contatti › <cliente> › Vendite e acquisti*: codice cliente, codice fornitore, Ns.
   referente, banca aziendale e banca Ri.Ba.; Codice Univoco e IPA nella sezione fatturazione elettronica.

![I campi 6.1 sulla scheda del cliente](img/cliente_vendite_acquisti.png)

## 6. Diritti

Il modulo non ne aggiunge: ogni campo segue i diritti del documento su cui sta.

| Chi | Vede | Modifica |
|---|---|---|
| Vendite / Utente | ordini, clienti, campi di vendita | ordini propri o tutti, secondo il gruppo |
| Magazzino / Utente | riparazioni (in Odoo 19 la riparazione si apre solo con questo gruppo), picking e DDT | riparazioni, picking |
| Assistenza sul campo / Dispatcher | rapporti tecnici, macchine (con il passo 1) | rapporti tecnici |
| Amministrazione: Impostazioni | campo **Numerazione preventivi** del team (gli altri non lo vedono) | team, azienda, sequenza |
| Contabilità / Fatturazione | fatture e righe con origine, nota, sconto, riparazione | fatture in bozza |

Lo step `access` dell'ETL ha dato ai tecnici 6.1 (Repair/User) Magazzino/Utente, Assistenza sul campo/Dispatcher e
Contratti/Utente.

## 7. Prova dopo l'installazione

1. Come utente vendite: *Vendite › Ordini › Ordini*, aprire un ordine: ci sono «Codice commessa convenzione» e
   «Giorni consegna».
2. Come tecnico: *Riparazioni › Ordini*, cercare la matricola di una macchina (es. «AR000296»), aprire la
   riparazione 26/0413: macchina, luogo, scheda **Richiesta**, bottone **Visite** con RT/16220.
3. Aprire RT/16220: scheda **Rapporto tecnico** con ore cliente 00:30.
4. *Assistenza sul campo › Dati principali › Attrezzature*: cercare per «Matricola» o «Numero inventario».
5. Come utente vendite: *Vendite › Ordini › Preventivi › Nuovo*, team **Assistenza**, salvare: il numero è
   `26/0185/A` (sul db `fornitureospedaliere19_travaso3` del 02/12/2026). Con team **Vendite** resta `2026/…/V`.
   Da una riparazione senza ordine, **Crea preventivo** dà il numero della riparazione (es. `26/0957`). Provato a
   schermo come sisidori il 02/12/2026: team scelto in testata, salvato, `26/0185/A`.

**Disinstallare.** *Applicazioni › SC Forniture Ospedaliere - Base › Disinstalla*. Si perdono le colonne del modulo
e quindi i dati 6.1 che portano (codici cliente, ore dei rapporti, matricole, ordine del cliente): su un db
migrato non va disinstallato. Disinstallare prima `fornitureospedaliere_report`, che dipende da questo modulo.

## 8. Punti da decidere con il cliente

1. **Serie «/A» e ordini nati dalle riparazioni** (decisione di Carlo del 02/12/2026, fatta nella 19.0.1.0.1). In
   6.1 la «/A» veniva dal negozio Assistenza (`sale_shop.sequence_id`): 1.331 ordini dal 2015 (200 nel 2026),
   **nessuno** creato da una riparazione. Gli ordini delle riparazioni prendevano il numero della riparazione
   («26/0957») e poi «26/0413 Consuntivo» (34.082 in tutto). In 19 è uguale: **Crea preventivo** della riparazione
   dà il numero della riparazione (team Assistenza), la «/A» resta ai preventivi diretti dell'Assistenza. Il team
   proposto per un preventivo nuovo è quello dell'utente (per sisidori il suo team-referente): per la «/A» va
   scelto **Assistenza** in testata prima di salvare, come in 6.1 si sceglieva il negozio.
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
