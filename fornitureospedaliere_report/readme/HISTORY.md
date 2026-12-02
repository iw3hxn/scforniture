## 19.0.1.0.1 (2026-12-02)

### Bugfixes

- Etichetta verde: in fondo esce l'etichetta vuota come in OpenERP 6.1, con lo stesso numero di pagine.
  Dove: arrivo di merce, menu ⚙ > Stampa > Stampa Etichetta Verde
  Come provarlo: stampare l'etichetta di un arrivo con 3 pezzi: 4 etichette, l'ultima bianca
- Verbale di collaudo: il carattere Tahoma (licenza Microsoft) è sostituito da DejaVu Sans Condensed, libero e con le stesse larghezze; righe e pagine restano quelle di OpenERP 6.1.
  Dove: consegna, menu ⚙ > Stampa > Verbale di Collaudo
  Come provarlo: stampare il verbale di una consegna e confrontarlo con quello di prima

## 19.0.1.0.0 (2026-12-02)

### Features

- Prima versione per Odoo 19: fattura, preventivo/ordine, ordine fornitore, DDT, verbale di collaudo, cartellini verdi, ordine di lavoro e rapporto tecnico escono come in OpenERP 6.1, con i dati migrati (codici cliente, banca Ri.Ba., referente, note e sconti di riga).
  Dove: sul documento, menu ⚙ > Stampa
  Come provarlo: aprire una fattura in Contabilità > Clienti > Fatture e scegliere ⚙ > Stampa > Fattura
