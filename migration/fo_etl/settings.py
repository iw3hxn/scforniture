"""Step «settings»: the configuration made by hand on the reference db (fornitureospedaliere19, 01-02/12/2026),
written once here so that a travaso from zero gives the same database.

Run it twice (scripts/travaso.sh does): right after the install, before «partners», and again at the end, after
«access». Every part checks what is already there and does only what is missing; a part whose records do not exist
yet (the fiscal positions come with «complete») waits for the second run.

1. Decimal precisions as in 6.1, before any document: «Product Price» = 6.1 «Sale Price» (3 digits; on the
   reference db set in SQL during the sales step, 01/12 ~21:15, after the invoices: 533 invoice lines carry
   3-decimal prices in 6.1) and «Product Unit» = 6.1 «Product UoM» (3; on the reference db only from «access», so
   documents imported before it rounded 3-decimal quantities to 2, e.g. 19/0109 −0,33 €).
2. Field Service › Settings › «Manage Equipment» (fieldservice.group_fsm_equipment), saved from the Settings
   screen on 02/12 at 00:23 UTC: without it nobody saw the Equipment menu. The other values of that screen are
   the defaults computed from the installed modules, so the screen is saved as the UI does (res.config.settings
   execute), which also writes the same system parameters.
3. Fiscal position «Italia Split Payment Privati» (6.1 id 15) gets the split payment taxes of the l10n_it
   position «Scissione dei Pagamenti» (done in a shell on 02/12 ~00:58 UTC): without them a new invoice to a
   private split payment customer gets ordinary VAT.
4. The six 6.1 positions without a 19 tax mapping (Carlo, 02/12/2026: link them to the 19 taxes). In 19 a
   position without taxes drops every tax that some position uses (account.fiscal.position.map_tax): a supplier
   bill under «Professionisti R.Acc. 20%» lost its 22% VAT. Mapping as in 6.1 (22% → 22% + withholding), on
   the 19 standard withholding taxes; see FP_TAXES.

Not here, because already in the steps: lots, multi-locations and the internal operation type (pickings, access),
«Manage Tags» (repairs), quantity precision and journals (access), «ML» linked to the metre (products), the bank
account notes removed (complete).
"""

import logging

_logger = logging.getLogger("fo_etl")

# 19 name → 6.1 name
PRECISIONS = {"Product Price": "Sale Price", "Product Unit": "Product UoM"}
OWN_SPLIT_POSITION = 15  # 6.1 account_fiscal_position id «Italia Split Payment Privati»

MINIMI_TAX = "0% Minimi"  # purchase from a «regime dei minimi/forfettario» supplier: no VAT
# 6.1 fiscal position id → {19 source tax xmlid: [19 taxes it becomes]}; the 6.1 mappings were on 22a (purchase)
# 2 reverse charge: 6.1 mapped 22a → 22art173a; 19 has the reverse charge purchase taxes «22% M/S IC»
# 9 «Provvigioni R.Acc. 23% sul 20%»: mapped on sale taxes in 6.1 but used on supplier bills (183 of them):
#   purchase side, as used. ENASARCO at the 19 standard rate (8,5%), not the 6.1 14,20% on 50%: the rate is the law's.
WITHHOLDING = {7: ["account.{c}_20awi"], 8: ["account.{c}_23awo", "account.{c}_enasarcoa"],
               9: ["account.{c}_23awn", "account.{c}_enasarcoa"], 16: ["account.{c}_23awo", "account.{c}_enasarcoa"]}
VAT_22 = ("account.{c}_22am", "account.{c}_22as")
FP_TAXES = {
    2: {"account.{c}_22am": ["account.{c}_22rcm"], "account.{c}_22as": ["account.{c}_22rcs"]},
    14: {src: [MINIMI_TAX] for src in VAT_22},
    **{fp: {src: [src, *taxes] for src in VAT_22} for fp, taxes in WITHHOLDING.items()},
}


class SettingsStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.report = []

    def run(self):
        self.precisions()
        self.field_service()
        self.split_payment_private()
        self.fiscal_position_taxes()
        self.prepayment_accounts()
        for line in self.report:
            _logger.info("settings: %s", line)

    def precisions(self):
        for name19, name61 in PRECISIONS.items():
            rows = self.etl.rows("SELECT digits FROM decimal_precision WHERE name = %s", (name61,))
            precision = self.env["decimal.precision"].search([("name", "=", name19)])
            if rows and precision and precision.digits < rows[0]["digits"]:
                precision.digits = rows[0]["digits"]
            self.report.append(f"precisione «{name19}» {precision.digits} decimali (6.1 «{name61}» {rows[0]['digits'] if rows else '-'})")

    def field_service(self):
        group = self.env.ref("fieldservice.group_fsm_equipment")
        if group in self.env.ref("base.group_user").implied_ids:
            self.report.append("Field Service «Gestisci attrezzatura» già attivo")
            return
        if self.env.company.chart_template != "it":
            # why: saving the settings screen before the Italian chart is loaded would install the generic chart
            self.report.append("Field Service «Gestisci attrezzatura»: rimandato al secondo giro (piano dei conti non ancora caricato)")
            return
        settings = self.env["res.config.settings"].create({"group_fsm_equipment": True})
        settings.execute()
        self.report.append("Field Service «Gestisci attrezzatura» attivato (Impostazioni salvate come dalla UI)")

    def split_payment_private(self):
        own = self.env["account.fiscal.position"].browse(self.etl.new_id("account_fiscal_position", OWN_SPLIT_POSITION))
        standard = self.env.ref(f"account.{self.env.company.id}_split_payment_fiscal_position", raise_if_not_found=False)
        if not own or not standard:
            self.report.append("posizione «Italia Split Payment Privati»: rimandata (posizione non ancora creata dallo step complete)")
            return
        taxes = self.env["account.tax"].with_context(active_test=False).search([("fiscal_position_ids", "in", standard.ids)])
        missing = taxes.filtered(lambda tax: own not in tax.fiscal_position_ids)
        for tax in missing:
            tax.fiscal_position_ids = [(4, own.id)]
        self.report.append(
            f"posizione «{own.name}»: {len(taxes)} imposte di «{standard.name}» ({', '.join(taxes.mapped('name'))}), {len(missing)} aggiunte ora"
        )

    def _minimi_tax(self):
        Tax = self.env["account.tax"].with_context(active_test=False)
        tax = Tax.search([("name", "=", MINIMI_TAX), ("type_tax_use", "=", "purchase")], limit=1)
        if not tax:
            # why: «0% S» is already a target in «EU B2C»: giving it 22% as origin would add it there too
            tax = self.env.ref(f"account.{self.env.company.id}_00as").copy({
                "name": MINIMI_TAX, "description": "Regime dei minimi/forfettario (art. 1 c. 54-89 L. 190/2014)",
                "fiscal_position_ids": [(5, 0, 0)],
            })
        return tax

    def fiscal_position_taxes(self):
        Fp = self.env["account.fiscal.position"]
        company = self.env.company.id
        for old_id, mapping in FP_TAXES.items():
            position = Fp.browse(self.etl.new_id("account_fiscal_position", old_id))
            if not position:
                self.report.append(f"posizione 6.1 {old_id}: rimandata (non ancora creata dallo step complete)")
                continue
            for src_ref, targets in mapping.items():
                src = self.env.ref(src_ref.format(c=company))
                for target_ref in targets:
                    target = self._minimi_tax() if target_ref == MINIMI_TAX else self.env.ref(target_ref.format(c=company))
                    # a target «replaces» its source; the source kept next to a withholding replaces itself
                    if src not in target.original_tax_ids:
                        target.original_tax_ids = [(4, src.id)]
                    if target not in position.tax_ids:
                        position.tax_ids = [(4, target.id)]
            self.report.append(f"posizione «{position.name}»: {', '.join(position.tax_ids.mapped('name'))}")

    def prepayment_accounts(self):
        """Ratei e risconti attivi as current assets.

        why: l10n_it_financial_statements_report 19.0 lists asset_prepayments among the negative-sign types, so the
        balance sheet subtracts them from the assets (2024: 3.144,73 € shown as −3.144,73, assets − liabilities
        6.289,46 below the result). Fixed upstream for 18.0 in OCA/l10n-italy#5377 (open since 24/10/2026), not
        yet on 19.0: no patch of ours, the two accounts take the type the report sums with the right sign.
        """
        accounts = self.env["account.account"].with_context(active_test=False).search([("account_type", "=", "asset_prepayments")])
        if accounts:
            accounts.write({"account_type": "asset_current"})
        self.report.append(f"ratei/risconti attivi come attività correnti: {len(accounts)} conti ({', '.join(accounts.mapped('code'))})")
