"""Step «vat_settlements»: the 6.1 VAT settlements as OCA l10n_it_account_vat_period_end_settlement statements.

6.1 shape (measured on the 01/12/2026 dump): 20 account_vat_period_end_statement (3 months of 2015, 2025-2026
monthly plus the 1st quarter 2025, and the annual prospect 2025), all confirmed, each with its entry; 296 debit
lines, 435 credit lines, 3 generic lines; the last one is «Mese 6 2026» (30/06/2026).

What the step does
- statement ← 6.1 statement: date, journal, authority account and partner, previous credit/debit with their
  accounts, interests, last printed page; «year» statements are the annual prospect (annual = True);
- the entry is the one migrated by step «moves» (account_move_<id>): no entry is created or changed. The state
  (confirmed / paid) and the residual are computed by 19 from that entry;
- debit / credit lines keep the 6.1 account and amount; the tax is the 19 tax of the 6.1 tax on that tax code (as
  step «taxes» maps it), or, for the 2015 codes without a tax, the standard tax of the same direction (reported);
- periods: the «Month» date ranges of step «fiscal_years» (account_period_<id>), the annual prospect takes the
  «Fiscal Year» range of its year.

Checks (reported, never forced): the authority amount 19 computes from the lines against the authority line of the
entry, and the credit carried from one settlement to the next.
"""

import logging

from .common import QUIET
from .taxes import STANDARD, TaxStep

_logger = logging.getLogger("fo_etl")

# 6.1 split payment counter-taxes (-22%, -5%, -4% on a sale line) → the negative child of the 19 split payment group
SPLIT_COUNTER = {"22v17": "22vsp_storno", "Iva al 5% vend SPLIT": "5vsp_storno", "4v17": "4vsp_storno", "4v17old": "4vsp_storno"}


class VatSettlementStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.taxes = TaxStep(etl)

    # ------------------------------------------------------------ tax of a 6.1 tax code
    def _tax(self, kind, tax_code_id):
        """19 tax for a 6.1 tax code: the mapped tax of the first 6.1 tax on that code, never a new one."""
        olds = [t for t in self.taxes.src.values() if tax_code_id in (t["tax_code_id"], t["ref_tax_code_id"])]
        olds.sort(key=lambda t: (t["type_tax_use"] not in (kind, "all"), t["parent_id"] is not None, t["id"]))
        for old in olds:
            std = STANDARD.get((kind, old["description"])) or (kind == "sale" and SPLIT_COUNTER.get(old["description"]))
            if std:
                return self.taxes.std(std), True
            replica = self.etl.new_id("account_tax_replica", self.taxes._replica_key(kind, old["id"]))
            if replica:
                return self.env["account.tax"].browse(replica), True
        if olds:
            return self.taxes._template(kind, olds[0]), False
        return self.taxes.std("22v" if kind == "sale" else "22am"), False

    def _lines(self, table, kind, statement61, codes):
        result = []
        for row in self.etl.rows(f"SELECT * FROM {table} WHERE statement_id = %s ORDER BY id", (statement61,)):  # table names are constants
            vals = {"account_id": self.etl.new_id("account_account", row["account_id"]), "amount": float(row["amount"] or 0)}
            if kind:
                tax, exact = self._tax(kind, row["tax_code_id"])
                if not exact:
                    code = codes.get(row["tax_code_id"], {})
                    self.etl.issue("vat_line_tax_approx", table, row["id"], code.get("code", ""),
                                   f"codice IVA 6.1 «{code.get('name')}» senza imposta mappata: imposta 19 {tax.name}")
                vals["tax_id"] = tax.id
            else:
                vals["name"] = "6.1"
            result.append((0, 0, vals))
        return result

    def run(self):
        codes = {c["id"]: c for c in self.etl.rows("SELECT id, code, name FROM account_tax_code")}
        statements = self.etl.rows("SELECT * FROM account_vat_period_end_statement ORDER BY date, id")
        periods = self.etl.rows("SELECT id, vat_statement_id, y_vat_statement_id, fiscalyear_id FROM account_period")
        done = self.etl.id_map("account_vat_period_end_statement")
        items = []
        for s in statements:
            if s["id"] in done:
                continue
            move = self.etl.new_id("account_move", s["move_id"])
            if s["move_id"] and not move:
                self.etl.issue("vat_move_missing", "account_vat_period_end_statement", s["id"], s["name"], f"registrazione 6.1 {s['move_id']} non migrata")
            annual = s["type"] == "year"
            if annual:
                years = {p["fiscalyear_id"] for p in periods if p["y_vat_statement_id"] == s["id"]}
                ranges = [self.etl.new_id("account_fiscalyear_range", y) for y in years]
            else:
                ranges = [self.etl.new_id("account_period", p["id"]) for p in periods if p["vat_statement_id"] == s["id"]]
            ranges = [r for r in ranges if r]
            if not ranges:
                self.etl.issue("vat_periods_missing", "account_vat_period_end_statement", s["id"], s["name"], "nessun periodo 19 per la liquidazione")
            items.append((s["id"], {
                "date": s["date"],
                "journal_id": self.etl.new_id("account_journal", s["journal_id"]),
                "move_id": move,
                "annual": annual,
                "authority_partner_id": self.etl.new_id("res_partner", s["authority_partner_id"]),
                "authority_vat_account_id": self.etl.new_id("account_account", s["authority_vat_account_id"]),
                "previous_credit_vat_account_id": self.etl.new_id("account_account", s["previous_credit_vat_account_id"]),
                "previous_credit_vat_amount": float(s["previous_credit_vat_amount"] or 0),
                "previous_debit_vat_account_id": self.etl.new_id("account_account", s["previous_debit_vat_account_id"]),
                "previous_debit_vat_amount": float(s["previous_debit_vat_amount"] or 0),
                "payment_term_id": self.etl.new_id("account_payment_term", s["payment_term_id"]),
                "interest": bool(s["interest"]),
                "interest_percent": s["interest_percent"] or 0.0,
                "fiscal_page_base": s["fiscal_page_base"] or 0,
                "fiscal_year": str(s["date"].year),
                "company_id": self.env.company.id,
                "debit_vat_account_line_ids": self._lines("statement_debit_account_line", "sale", s["id"], codes),
                "credit_vat_account_line_ids": self._lines("statement_credit_account_line", "purchase", s["id"], codes),
                "generic_vat_account_line_ids": self._lines("statement_generic_account_line", None, s["id"], codes),
                "date_range_ids": [(6, 0, ranges)],
            }))
        records = self.etl.create_batch("account_vat_period_end_statement", "account.vat.period.end.statement", items, context=QUIET)
        self.check(records, statements)

    def check(self, records, statements):
        """Authority amount against the entry, and the credit carried to the next settlement."""
        if not records:
            return
        by_old = {old: self.env["account.vat.period.end.statement"].browse(new)
                  for old, new in self.etl.id_map("account_vat_period_end_statement").items()}
        previous = None
        for s in statements:
            st = by_old.get(s["id"])
            if not st or st not in records:
                continue
            authority_lines = st.move_id.line_ids.filtered(lambda l, st=st: l.account_id == st.authority_vat_account_id)
            # entry: the authority line is a debit when VAT is owed to the State (credit side of 4800…), sign as 6.1
            entry_amount = round(-sum(authority_lines.mapped("balance")), 2)
            # 6.1 writes off the previous credit/debit on its own account: when that is the authority account
            # (469 «Erario c/IVA» here) the entry shows only the net change
            expected = st.authority_vat_amount
            if st.previous_credit_vat_account_id == st.authority_vat_account_id:
                expected += st.previous_credit_vat_amount
            if st.previous_debit_vat_account_id == st.authority_vat_account_id:
                expected -= st.previous_debit_vat_amount
            if st.move_id and round(expected, 2) != entry_amount:
                self.etl.issue("vat_amount_differs", "account_vat_period_end_statement", s["id"], s["name"],
                               f"importo erario 19 {st.authority_vat_amount:.2f} (netto dei riporti {expected:.2f}) ≠ riga erario della registrazione {entry_amount:.2f}")
            if previous is not None and not s["type"] == "year":
                carried = round(max(-previous.authority_vat_amount, 0), 2)
                if carried != round(st.previous_credit_vat_amount, 2):
                    self.etl.issue("vat_credit_carry", "account_vat_period_end_statement", s["id"], s["name"],
                                   f"credito riportato {st.previous_credit_vat_amount:.2f}, la liquidazione precedente chiude a credito {carried:.2f}")
            if s["type"] != "year":
                previous = st
        _logger.info("vat_settlements: %s statements", len(records))
