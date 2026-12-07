# OCA modules still in pull request

Copies kept in this repo so that the production server needs only this repo plus the OCA 19.0 branches.
This folder goes in the `addons_path` **before** `l10n-italy`: otherwise the upstream module wins.

| Module | Source | Why |
|---|---|---|
| `l10n_it_riba_oca` | `DueEsseTi/OCA-PR` branch `19.0-test`, commit `c6a9b1f`, plus `migration/patches/l10n_it_riba_oca_get_view.patch` (broken `get_view` removed, as in OCA/l10n-italy#5090) | not yet in OCA `l10n-italy` 19.0 |
| `l10n_it_financial_statements_report` | `DueEsseTi/OCA-PR` branch `19.0-test`, commit `c6a9b1f` (19.0.1.0.1) | prepayments with the asset sign, OCA/l10n-italy#5377 |

The step `verify` of the migration stops if the loaded `l10n_it_financial_statements_report` still gives the prepayments
the negative sign. When OCA merges the two pull requests, remove the folder from the repo and from the `addons_path`.
