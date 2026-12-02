# SC Forniture Ospedaliere — Odoo 19

Migration of SC Forniture Ospedaliere from OpenERP 6.1 to Odoo 19 Community + OCA.

- `fornitureospedaliere_base/`: the customer's fields and rules (repairs and field service, «/A» series, RiBa bank,
  shared numbering of the journals). Installation guide in `doc/guida_installazione.pdf`.
- `fornitureospedaliere_report/`: the prints, laid out as the 6.1 ones. Installation guide in `doc/`.
- `migration/`: the ETL 6.1 → 19 (`run.py --step <step>`, dry run by default, `--commit` to keep) and
  `migration/scripts/travaso.sh`, the go-live from scratch on a new database.

Dependencies outside this repo: OCA `fieldservice`, `agreement`, `brand`, `l10n-italy` 19.0 and the RiBa module
`l10n_it_riba_oca` (OCA pull request, not merged yet).
