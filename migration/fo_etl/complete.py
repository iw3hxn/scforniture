"""Step «complete»: the 6.1 data that prints and users read, left out by the document steps.

Measured on the 01/12/2026 dump (data_needed and open_points of the document steps):
- partners: customer/vendor code (1.125 / 1.740), fax of 867 addresses, Codice Univoco (85 + 14 addresses), IPA code
  (29 + 3), the parent company of 44 partners, company bank (1.040), customer's RiBa bank (177), contact person (647),
  payment term and fiscal position properties (2.537 / 2.644);
- banks: the res_bank rows in use (583 of 121.926 of the ABI/CAB register), 746 res_partner_bank (9 of ours);
- payment terms: the terms used by partners and not by documents, the RiBa flag, the Italian names and notes;
- fiscal positions: the 6.1 positions without a 19 equivalent (withholdings, reverse charge, «minimi», split payment
  for private customers) and the 6.1 note of the split payment;
- documents: payment term, bank account, fiscal position on invoices; payment term and fiscal position on orders;
  the contact person (section_id) on sale orders;
- lines: origin, note, typed discount and repair of the invoice lines; typed discount of purchase lines; note and
  S/P balance of stock moves;
- the receivable line of PA/2017/0587 and PA/2018/0541 that carries a product (invoices step, ledger alignment);
- labels: 6.1 names of the standard taxes on the invoice, Italian names of the units of measure.

Posted documents are written with SQL only on descriptive fields (no recomputation of due dates, taxes, totals):
the historical due dates and amounts are the 6.1 ones. Re-running the step is harmless.
"""

import json
import logging
import re
from collections import defaultdict
from html import escape

import psycopg2.extras

from odoo import Command

from .common import QUIET
from .sales import ALIGN_LINE, FISCAL_POSITIONS

_logger = logging.getLogger("fo_etl")

# 6.1 fiscal positions mapped onto an existing 19 one besides FISCAL_POSITIONS (same treatment, other 6.1 name)
MORE_FISCAL_POSITIONS = {
    "Regime Intra CEE vendite": "intra",
    "Regime Intra CEE acquisti TD18": "intra",
}
# 6.1 positions that keep their own record in 19 even if FISCAL_POSITIONS maps them (different printed note)
OWN_FISCAL_POSITIONS = {"Italia Split Payment Privati"}
SPLIT_PAYMENT = "Italia Split Payment"

# 19 standard tax (xmlid without the company prefix) → 6.1 tax description whose name is printed on the invoice
TAX_LABELS = {
    "22v": "22v", "10v": "10v", "4v": "4v", "5v": "Iva 5% vend", "00art15v": "00art15v",
    "22am": "22a", "10am": "10a", "4am": "4a", "5am": "05-IVA-A", "00art15a": "00art15a",
    "22vsp_group": "22v17", "22vsp_storno": "22v17", "4vsp_group": "4v17", "4vsp_storno": "4v17",
    "5vsp_group": "Iva al 5% vend SPLIT", "5vsp_storno": "Iva al 5% vend SPLIT",
}


def _clean(value):
    value = (value or "").strip()
    return value or False


def _sanitize(number):
    return re.sub(r"\W+", "", number or "").upper()


class CompleteStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.cr = etl.env.cr
        self.counts = {}

    # ------------------------------------------------------------- helpers
    def _update(self, table, column, pairs, sql_type):
        """Set ``column`` = value on ``table`` rows; returns how many rows changed.

        why: plain SQL on descriptive columns, so that posted documents keep their 6.1 amounts and due dates and
        partners do not go through the address/commercial sync of res.partner.write.
        """
        # one value per row, the last one wins; a missing value (unmapped id) is NULL, except for booleans
        pairs = list({rid: (value if value is not False or sql_type == "bool" else None) for rid, value in pairs if rid}.items())
        if not pairs:
            return 0
        self.env.flush_all()
        changed = psycopg2.extras.execute_values(
            self.cr._obj,
            f"UPDATE {table} AS t SET {column} = v.val FROM (VALUES %s) AS v(rid, val) "  # names are constants
            f"WHERE t.id = v.rid AND t.{column} IS DISTINCT FROM v.val RETURNING t.id",
            pairs, template=f"(%s, %s::{sql_type})", page_size=1000, fetch=True,
        )
        self.env.invalidate_all()
        return len(changed)

    def _count(self, key, value):
        self.counts[key] = self.counts.get(key, 0) + value

    def run(self):
        self.banks()
        self.payment_terms()
        self.fiscal_positions()
        self.referents()
        self.partners()
        self.riba_accounts()
        self.riba_configurations()
        self.partner_properties()
        self.invoices()
        self.orders()
        forced = self.fix_receivable_products()
        self.invoice_lines(forced)
        self.purchase_lines()
        self.stock_moves()
        self.labels()
        self.legacy_names()
        self.tax_line_order()
        self.bank_print_names()
        self.sale_line_notes()
        self.repair_notes()
        self.picking_addresses()
        self.delivery_note_recipients()
        self.contact_addresses()
        self.company_einvoice()
        _logger.info("complete: %s", self.counts)

    # ====================================================== company e-invoice
    def company_einvoice(self):
        """Regime fiscale e REA dell'azienda come in 6.1 (res_company.fatturapa_fiscal_position_id, res_partner.rea_*).

        Senza il regime fiscale la 19 non genera la FatturaPA («Le aziende devono avere un Regime Fiscale»).
        rea_office della 6.1 punta a res_province (l10n_it 6.1), non a res_country_state: si passa dalla sigla.
        """
        row = self.etl.rows(
            """SELECT f.code AS tax_system, pr.code AS rea_province, p.rea_code, p.rea_capital, p.rea_member_type,
                      p.rea_liquidation_state
               FROM res_company c JOIN res_partner p ON p.id = c.partner_id
               LEFT JOIN fatturapa_fiscal_position f ON f.id = c.fatturapa_fiscal_position_id
               LEFT JOIN res_province pr ON pr.id = p.rea_office
               WHERE c.id = 1"""
        )[0]
        company = self.env.company
        vals = {"l10n_it_tax_system": row["tax_system"] or False}
        office = self.env["res.country.state"].search(
            [("country_id.code", "=", "IT"), ("code", "=", row["rea_province"])], limit=1) if row["rea_province"] else False
        if office and row["rea_code"]:
            vals.update({
                "l10n_it_has_eco_index": True,
                "l10n_it_eco_index_office": office.id,
                "l10n_it_eco_index_number": row["rea_code"],
                "l10n_it_eco_index_share_capital": float(row["rea_capital"] or 0),
                "l10n_it_eco_index_sole_shareholder": row["rea_member_type"] or "NO",
                "l10n_it_eco_index_liquidation_state": row["rea_liquidation_state"] or "LN",
            })
        else:
            self.etl.issue("company_rea_missing", "res_company", 1, company.name, f"REA 6.1 incompleto: {dict(row)}")
        company.write(vals)
        self.counts["company_einvoice"] = 1

    # =============================================================== banks
    def banks(self):
        used = self.etl.rows(
            """SELECT * FROM res_bank WHERE id IN (SELECT bank FROM res_partner_bank UNION SELECT bank_riba_id FROM res_partner)
               ORDER BY id"""
        )
        countries = {r["id"]: r["code"] for r in self.etl.rows("SELECT id, code FROM res_country")}
        country_ids = {c.code: c.id for c in self.env["res.country"].search([])}
        items = []
        for bank in used:
            name = _clean(bank["name"]) or " ".join(filter(None, [_clean(bank["abi"]), _clean(bank["cab"])])) or "/"
            items.append((bank["id"], {
                "name": name,
                "bic": _clean(bank["bic"]),
                "abi": _clean(bank["abi"]),
                "cab": _clean(bank["cab"]),
                "street": _clean(bank["street"]),
                "street2": _clean(bank["street2"]),
                "zip": _clean(bank["zip"]),
                "city": _clean(bank["city"]),
                "phone": _clean(bank["phone"]),
                "email": _clean(bank["email"]),
                "country": country_ids.get((countries.get(bank["country"]) or "").upper(), False),
                "banca_estera": bool(bank["banca_estera"]),
                "active": bank["active"] is not False,
            }))
        created = self.etl.create_batch("res_bank", "res.bank", items, context=QUIET)
        self._count("res.bank", len(created))

        rows = self.etl.rows("SELECT * FROM res_partner_bank ORDER BY id")
        done = self.etl.id_map("res_partner_bank")
        existing = {}
        for acc in self.env["res.partner.bank"].with_context(active_test=False).search([]):
            existing[(acc.partner_id.id, acc.sanitized_acc_number)] = acc.id
        items, merged = [], []
        for row in rows:
            if row["id"] in done:
                continue
            partner = self.etl.new_id("res_partner", row["partner_id"])
            number = _clean(row["acc_number"])
            if not partner or not number:
                self.etl.issue("bank_account_skipped", "res_partner_bank", row["id"], row["acc_number"] or "",
                               "conto senza partner o senza numero: non portato")
                continue
            key = (partner, _sanitize(number))
            if key in existing:
                # why: 19 allows one account number per holder; the 6.1 copies (same IBAN typed again) become one
                merged.append((row["id"], existing[key]))
                self.etl.issue("bank_account_merged", "res_partner_bank", row["id"], number,
                               "stesso IBAN dello stesso intestatario già presente: unito a quel conto 19")
                continue
            existing[key] = None  # placeholder: the record is created in the batch below
            items.append((row["id"], {
                "partner_id": partner,
                "acc_number": number,
                "bank_id": self.etl.new_id("res_bank", row["bank"]),
                "acc_holder_name": _clean(row["owner_name"]),
                "sequence": row["sequence"] or 10,
            }))
        created = self.etl.create_batch("res_partner_bank", "res.partner.bank", items, context=QUIET)
        self._count("res.partner.bank", len(created))
        if created:
            # why: res.partner.bank.create logs «Bank Account #n created» on the partner whatever the context
            # (730 notes dated the migration day on 02/12/2026); the 6.1 history has no such note
            self.env.flush_all()
            self.cr.execute(
                """DELETE FROM mail_message WHERE model = 'res.partner' AND message_type = 'notification'
                   AND res_id = ANY(%s) AND body LIKE '%%data-oe-model="res.partner.bank"%%'""",
                (created.partner_id.ids,))
            self._count("bank account notes removed", self.cr.rowcount)
        for acc in created:
            existing[(acc.partner_id.id, acc.sanitized_acc_number)] = acc.id
        # merged copies point to the record created for the first copy
        merged = [(old, new or existing.get(self._key_of(rows, old))) for old, new in merged]
        self.etl.bind("res_partner_bank", "res.partner.bank", [(old, new) for old, new in merged if new])

        # our accounts: 6.1 kept them on its company partner, which the partners step imported as a partner of its
        # own; in 19 they belong to the company partner, so that invoices, journals and RiBa find them.
        # why: plain SQL on the holder of the account, the documents keep pointing to the same account
        company_partner = self.env.company.partner_id.id
        legacy_company = self.etl.new_id("res_partner", self.etl.rows("SELECT partner_id FROM res_company ORDER BY id LIMIT 1")[0]["partner_id"])
        if legacy_company and legacy_company != company_partner:
            self.env.flush_all()
            self.cr.execute("UPDATE res_partner_bank SET partner_id = %s WHERE partner_id = %s", (company_partner, legacy_company))
            self._count("company bank accounts moved to the company", self.cr.rowcount)
            self.env.invalidate_all()
        # our accounts that 6.1 tied to a bank journal: the journal shows its account number in 19 too
        for row in rows:
            journal = self.env["account.journal"].browse(self.etl.new_id("account_journal", row["journal_id"]))
            account = self.etl.new_id("res_partner_bank", row["id"])
            if not journal or not account or journal.type != "bank" or journal.bank_account_id:
                continue
            if self.env["res.partner.bank"].browse(account).partner_id.id != company_partner:
                continue
            journal.bank_account_id = account
            self._count("account.journal bank account", 1)

    def _key_of(self, rows, old_id):
        row = next(r for r in rows if r["id"] == old_id)
        return (self.etl.new_id("res_partner", row["partner_id"]), _sanitize(row["acc_number"]))

    # ======================================================= payment terms
    def payment_terms(self):
        terms = self.etl.rows("SELECT * FROM account_payment_term ORDER BY id")
        by_partner = {
            int(r["value_reference"].split(",")[1])
            for r in self.etl.rows("SELECT value_reference FROM ir_property WHERE name = 'property_payment_term' AND value_reference IS NOT NULL")
        }
        todo = [t for t in terms if t["id"] in by_partner and not self.etl.new_id("account_payment_term", t["id"])]
        if todo:
            self._create_terms(todo)
        names = defaultdict(dict)
        for tr in self.etl.rows(
            """SELECT name, res_id, value FROM ir_translation
               WHERE name IN ('account.payment.term,name', 'account.payment.term,note') AND lang = 'it_IT'
                 AND coalesce(value, '') <> '' ORDER BY id"""
        ):
            names[tr["res_id"]][tr["name"].split(",")[1]] = tr["value"]
        Term = self.env["account.payment.term"].with_context(active_test=False, **QUIET)
        riba = translated = 0
        for term in terms:
            new = self.etl.new_id("account_payment_term", term["id"])
            if not new:
                continue
            record = Term.browse(new)
            if record.riba != bool(term["riba"]):
                record.riba = bool(term["riba"])
                riba += 1
            it = {k: v.strip() for k, v in names.get(term["id"], {}).items() if v.strip()}
            if it:
                record.with_context(lang="it_IT").write(it)
                translated += 1
        self._count("payment term riba", riba)
        self._count("payment term it_IT", translated)

    def _create_terms(self, terms):
        """Same conversion as the sales step (``SaleStep._payment_terms``), for the terms used only by partners."""
        lines = defaultdict(list)
        for row in self.etl.rows("SELECT * FROM account_payment_term_line WHERE payment_id = ANY(%s) ORDER BY payment_id, sequence, id",
                                 ([t["id"] for t in terms],)):
            lines[row["payment_id"]].append(row)
        items = []
        for term in terms:
            commands, total, approx = [], 0.0, False
            rows = lines.get(term["id"]) or [{"value": "balance", "value_amount": 0, "days": 0, "days2": 0, "months": 0}]
            for index, row in enumerate(rows):
                months = row["months"] or 0
                approx = approx or bool(months)
                if row["value"] == "procent" and index < len(rows) - 1:
                    percent = round(float(row["value_amount"] or 0) * 100, 4)
                else:
                    percent = round(100.0 - total, 4)
                total += percent
                vals = {"value": "percent", "value_amount": percent, "nb_days": (row["days"] or 0) + 30 * months}
                if row["days2"] == -1:
                    vals.update(delay_type="days_end_of_month_on_the", days_next_month="0")
                elif (row["days2"] or 0) > 0:
                    vals.update(delay_type="days_end_of_month_on_the", days_next_month=str(min(row["days2"], 31)))
                else:
                    vals["delay_type"] = "days_after"
                commands.append(Command.create(vals))
            if approx:
                self.etl.issue("payment_term_months", "account_payment_term", term["id"], term["name"],
                               "6.1 conta i mesi di calendario, 19 i giorni: mesi × 30 giorni (scadenze future ±1-2 giorni)")
            items.append((term["id"], {"name": term["name"], "active": bool(term["active"]), "note": term["note"] or False, "line_ids": commands}))
        created = self.etl.create_batch("account_payment_term", "account.payment.term", items, context=QUIET)
        self._count("payment term created", len(created))

    # ===================================================== fiscal positions
    def fiscal_positions(self):
        """Every 6.1 position gets a 19 one (``account_fiscal_position_<id>``): the l10n_it one when it is the same
        treatment, otherwise a copy with the 6.1 name and note (no tax mapping: the 6.1 lines keep their taxes)."""
        prefix = f"account.{self.env.company.id}_"
        mapping = dict(FISCAL_POSITIONS, **MORE_FISCAL_POSITIONS)
        rows = self.etl.rows(
            """SELECT f.*, (SELECT value FROM ir_translation t WHERE t.name = 'account.fiscal.position,note' AND t.res_id = f.id
                                AND t.lang = 'it_IT' AND coalesce(t.value, '') <> '' LIMIT 1) AS note_it
               FROM account_fiscal_position f
               WHERE EXISTS (SELECT 1 FROM account_invoice i WHERE i.fiscal_position = f.id)
                  OR EXISTS (SELECT 1 FROM sale_order s WHERE s.fiscal_position = f.id)
                  OR EXISTS (SELECT 1 FROM purchase_order p WHERE p.fiscal_position = f.id)
                  OR EXISTS (SELECT 1 FROM ir_property p WHERE p.name = 'property_account_position'
                             AND p.value_reference = 'account.fiscal.position,' || f.id)
               ORDER BY f.id"""
        )
        done = self.etl.id_map("account_fiscal_position")
        Fp = self.env["account.fiscal.position"].with_context(**QUIET)
        bind, items = [], []
        for fp in rows:
            if fp["id"] in done:
                continue
            target = mapping.get(fp["name"]) if fp["name"] not in OWN_FISCAL_POSITIONS else None
            record = self.env.ref(prefix + target, raise_if_not_found=False) if target else None
            if record:
                bind.append((fp["id"], record.id))
                continue
            items.append((fp["id"], {
                "name": fp["name"].strip(),
                "note": fp["note"] or False,
                "sequence": fp["sequence"] or 10,
                "active": fp["active"] is not False,
                "auto_apply": False,
            }))
            taxes = self.etl.rows("SELECT count(*) AS n FROM account_fiscal_position_tax WHERE position_id = %s", (fp["id"],))[0]["n"]
            if taxes:
                self.etl.issue("fiscal_position_no_tax_map", "account_fiscal_position", fp["id"], fp["name"],
                               f"{taxes} corrispondenze di imposta 6.1 non portate: la posizione 19 non sostituisce imposte")
        self.etl.bind("account_fiscal_position", "account.fiscal.position", bind)
        created = self.etl.create_batch("account_fiscal_position", "account.fiscal.position", items, context=QUIET)
        self._count("fiscal position created", len(created))
        # the Italian note of the 6.1 positions, on the 19 position that prints it
        for fp in rows:
            if not fp["note_it"] or (fp["name"] != SPLIT_PAYMENT and fp["name"] not in OWN_FISCAL_POSITIONS):
                continue
            record = Fp.browse(self.etl.new_id("account_fiscal_position", fp["id"]))
            record.with_context(lang="en_US").note = fp["note"] or fp["note_it"]
            record.with_context(lang="it_IT").note = fp["note_it"]
            self._count("fiscal position note", 1)

    # ========================================================== referents
    def referents(self):
        """6.1 sale teams were one per person («Simona Virgili 0734-673043»): the «Ns. referente» of the order."""
        rows = self.etl.rows("SELECT * FROM crm_case_section ORDER BY id")
        items = [(r["id"], {
            "name": r["name"].strip(),
            "user_id": self.etl.new_id("res_users", r["user_id"]),
            "note": _clean(r["note"]),
            "active": r["active"] is not False,
            "sequence": 100 + r["id"],
        }) for r in rows]
        created = self.etl.create_batch("crm_case_section", "crm.team", items, context=QUIET)
        self._count("crm.team (referents)", len(created))

    # ========================================================== riba accounts
    def riba_accounts(self):
        """A bank account for the RiBa customers that 6.1 knew only by their RiBa bank (ABI/CAB, no IBAN).

        why: Carlo, 02/12/2026: RiBa keep going out on ABI/CAB. The OCA RiBa file reads the debtor's ABI/CAB from a
        res.partner.bank (bank_abi/bank_cab, related to its bank); 160 of the 177 RiBa customers have no account at
        their 6.1 RiBa bank (res_partner.bank_riba_id), 88 no account at all, so their RiBa could not be issued.
        """
        Bank = self.env["res.partner.bank"].with_context(active_test=False)
        items = []
        for partner in self.env["res.partner"].with_context(active_test=False).search([("riba_bank_id", "!=", False)]):
            bank = partner.riba_bank_id
            if Bank.search_count([("partner_id", "=", partner.id), ("bank_id", "=", bank.id)]):
                continue
            # sequence 1: first of the partner's accounts, the one the 19 RiBa onchange proposes (6.1 used bank_riba_id)
            items.append({"partner_id": partner.id, "bank_id": bank.id, "acc_number": f"ABI {bank.abi} CAB {bank.cab}", "sequence": 1})
        created = Bank.with_context(**QUIET).create(items) if items else Bank
        self._count("riba account from ABI/CAB", len(created))
        if created:
            self.env.flush_all()
            self.cr.execute(
                """DELETE FROM mail_message WHERE model = 'res.partner' AND message_type = 'notification'
                   AND res_id = ANY(%s) AND body LIKE '%%data-oe-model="res.partner.bank"%%'""",
                (created.partner_id.ids,))
            # open RiBa invoices of these customers still to be issued: the account the 19 onchange would propose
            self.cr.execute(
                """UPDATE account_move m SET riba_partner_bank_id = b.id
                   FROM res_partner_bank b, res_partner p
                   WHERE b.id = ANY(%s) AND p.id = m.partner_id AND b.partner_id = p.commercial_partner_id
                     AND m.move_type IN ('out_invoice', 'out_refund') AND m.riba_partner_bank_id IS NULL
                     AND m.invoice_payment_term_id IN (SELECT id FROM account_payment_term WHERE riba)""",
                (created.ids,))
            self._count("invoices riba account set", self.cr.rowcount)

    def riba_configurations(self):
        """The two 6.1 RiBa configurations (BCC RIBA, CRE RIBA): without one 19 cannot issue a RiBa slip."""
        new = self.etl.new_id
        items = []
        for c in self.etl.rows("SELECT * FROM riba_configurazione ORDER BY id"):
            if new("riba_configurazione", c["id"]):
                continue
            items.append((c["id"], {
                "name": c["name"].strip(),
                "type": c["tipo"],
                "bank_id": new("res_partner_bank", c["bank_id"]),  # 6.1 bank_id = our res_partner_bank (IBAN)
                "acceptance_journal_id": new("account_journal", c["acceptance_journal_id"]),
                "acceptance_account_id": new("account_account", c["acceptance_account_id"]),
                "credit_journal_id": new("account_journal", c["accreditation_journal_id"]),
                "credit_account_id": new("account_account", c["accreditation_account_id"]),
                "bank_account_id": new("account_account", c["bank_account_id"]),
                "bank_expense_account_id": new("account_account", c["bank_expense_account_id"]),
                "past_due_journal_id": new("account_journal", c["unsolved_journal_id"]),
                "overdue_credit_account_id": new("account_account", c["overdue_effects_account_id"]),
                "protest_charge_account_id": new("account_account", c["protest_charge_account_id"]),
            }))
        created = self.etl.create_batch("riba_configurazione", "riba.configuration", items, context=QUIET)
        self._count("riba.configuration", len(created))
        # the SIA code of our accounts (A5MIH on BCC and CRE): the RiBa file refuses to start without it
        self._count("bank account codice_sia", self._update("res_partner_bank", "codice_sia", [
            (new("res_partner_bank", r["id"]), r["codice_sia"].strip())
            for r in self.etl.rows("SELECT id, codice_sia FROM res_partner_bank WHERE coalesce(codice_sia, '') <> ''")], "varchar"))

    # ============================================================ partners
    def partners(self):
        partners = self.etl.rows(
            """SELECT id, name, parent_id, individual, property_customer_ref, property_supplier_ref, unique_office_code,
                      ipa_code, company_bank_id, bank_riba_id, section_id
               FROM res_partner ORDER BY id"""
        )
        new = self.etl.new_id
        for column, key in (("customer_code", "property_customer_ref"), ("supplier_code", "property_supplier_ref")):
            self._count(f"partner {column}", self._update(
                "res_partner", column, [(new("res_partner", p["id"]), _clean(p[key])) for p in partners if _clean(p[key])], "varchar"))
        # address codes first, the partner's own value wins
        addresses = self.etl.rows("SELECT id, fax, unique_office_code, ipa_code FROM res_partner_address ORDER BY id")
        self._count("partner fax", self._update(
            "res_partner", "fax", [(new("res_partner_address", a["id"]), _clean(a["fax"])) for a in addresses if _clean(a["fax"])], "varchar"))
        # as typed in 6.1: IPA codes are lowercase in the IPA index (e.g. «aouora», 20 of 29) and are printed so
        for column in ("unique_office_code", "ipa_code"):
            pairs = [(new("res_partner_address", a["id"]), _clean(a[column])) for a in addresses if _clean(a[column])]
            pairs += [(new("res_partner", p["id"]), _clean(p[column])) for p in partners if _clean(p[column])]
            self._count(f"partner {column}", self._update("res_partner", column, pairs, "varchar"))
        self._count("partner company_bank_id", self._update(
            "res_partner", "company_bank_id",
            [(new("res_partner", p["id"]), new("res_partner_bank", p["company_bank_id"])) for p in partners if p["company_bank_id"]], "int"))
        self._count("partner riba_bank_id", self._update(
            "res_partner", "riba_bank_id",
            [(new("res_partner", p["id"]), new("res_bank", p["bank_riba_id"])) for p in partners if p["bank_riba_id"]], "int"))
        self._count("partner referent_team_id", self._update(
            "res_partner", "referent_team_id",
            [(new("res_partner", p["id"]), new("crm_case_section", p["section_id"])) for p in partners if p["section_id"]], "int"))
        ours = {r["id"] for r in self.etl.rows("SELECT id FROM res_partner_bank WHERE partner_id = (SELECT partner_id FROM res_company WHERE id = 1)")}
        for p in partners:
            if p["company_bank_id"] and p["company_bank_id"] not in ours:
                self.etl.issue("company_bank_not_ours", "res_partner", p["id"], p["name"],
                               f"banca aziendale 6.1 = conto {p['company_bank_id']} di un altro partner: portata com'è")
        self._parents(partners)

    def _parents(self, partners):
        """The 44 partners with a parent company in 6.1.

        Each stays its own commercial entity, as in 6.1 (it has its own invoices and receivable): a child that is not
        a company would hand its invoices to the parent in 19. The 6 marked «individual» in 6.1 with a parent (e.g.
        LABOR S.P.A.) become companies, otherwise the receivable per partner would move.
        """
        pairs, companies = [], []
        for p in partners:
            if not p["parent_id"]:
                continue
            child, parent = self.etl.new_id("res_partner", p["id"]), self.etl.new_id("res_partner", p["parent_id"])
            if not child or not parent:
                continue
            pairs.append((child, parent))
            if p["individual"]:
                companies.append((child, True))
                self.etl.issue("partner_individual_with_parent", "res_partner", p["id"], p["name"],
                               "persona fisica con azienda madre in 6.1: resta entità commerciale a sé (azienda) in 19")
        # why: res.partner.write(parent_id) copies the parent's address onto contacts and syncs commercial fields;
        # the 6.1 partner keeps its own address, VAT and accounting
        self._update("res_partner", "is_company", companies, "bool")
        changed = self._update("res_partner", "parent_id", pairs, "int")
        records = self.env["res.partner"].with_context(active_test=False).browse([c for c, _p in pairs])
        records.modified(["parent_id", "is_company"])
        self.env.flush_all()
        wrong = records.filtered(lambda r: r.commercial_partner_id != r)
        for record in wrong:
            self.etl.issue("partner_commercial_changed", "res_partner", record.id, record.name, "entità commerciale cambiata: da controllare")
        self._count("partner parent_id", changed)

    def partner_properties(self):
        """Payment term and fiscal position of the partner (6.1 ir_property) → 19 company-dependent fields."""
        Partner = self.env["res.partner"].with_context(active_test=False, **QUIET).with_company(self.env.company)
        for name, field, table in (
            ("property_payment_term", "property_payment_term_id", "account_payment_term"),
            ("property_account_position", "property_account_position_id", "account_fiscal_position"),
        ):
            groups = defaultdict(list)
            for row in self.etl.rows(
                "SELECT res_id, value_reference FROM ir_property WHERE name = %s AND res_id LIKE 'res.partner,%%' AND value_reference IS NOT NULL",
                (name,),
            ):
                partner = self.etl.new_id("res_partner", int(row["res_id"].split(",")[1]))
                value = self.etl.new_id(table, int(row["value_reference"].split(",")[1]))
                if partner and value:
                    groups[value].append(partner)
                elif partner:
                    self.etl.issue("partner_property_unmapped", "ir_property", row["res_id"], name, row["value_reference"])
            count = 0
            for value, ids in groups.items():
                records = Partner.browse(ids).filtered(lambda r, f=field, v=value: r[f].id != v)
                if records:
                    records.write({field: value})
                    count += len(records)
            self._count(f"partner {field}", count)

    # ============================================================ documents
    def invoices(self):
        rows = self.etl.rows("SELECT id, payment_term, partner_bank_id, fiscal_position FROM account_invoice")
        new = self.etl.new_id
        # why: posted invoices; writing invoice_payment_term_id through the ORM would rebuild the due-date lines,
        # which are the 6.1 ones (instalments, amounts, reconciliations)
        self._count("invoice payment term", self._update(
            "account_move", "invoice_payment_term_id",
            [(new("account_invoice", r["id"]), new("account_payment_term", r["payment_term"])) for r in rows], "int"))
        self._count("invoice partner_bank_id", self._update(
            "account_move", "partner_bank_id",
            [(new("account_invoice", r["id"]), new("res_partner_bank", r["partner_bank_id"])) for r in rows], "int"))
        # why: the fiscal position is descriptive here (printed note, FatturaPA); the line taxes are already the 6.1 ones
        self._count("invoice fiscal position", self._update(
            "account_move", "fiscal_position_id",
            [(new("account_invoice", r["id"]), new("account_fiscal_position", r["fiscal_position"])) for r in rows], "int"))

    def orders(self):
        new = self.etl.new_id
        for table, model_table in (("sale_order", "sale_order"), ("purchase_order", "purchase_order")):
            rows = self.etl.rows(f"SELECT id, payment_term, fiscal_position FROM {table}")  # constant
            # why: confirmed orders; the ORM write would re-apply the fiscal position to the line taxes, which are the
            # 6.1 ones
            self._count(f"{table} payment term", self._update(
                model_table, "payment_term_id",
                [(new(table, r["id"]), new("account_payment_term", r["payment_term"])) for r in rows], "int"))
            self._count(f"{table} fiscal position", self._update(
                model_table, "fiscal_position_id",
                [(new(table, r["id"]), new("account_fiscal_position", r["fiscal_position"])) for r in rows], "int"))
        # date_confirm: printed by the invoice in «Rif. Ns. Conferma Ordine … del …» (6.1 date_confirm or date_order)
        rows = self.etl.rows("SELECT id, date_confirm FROM sale_order WHERE date_confirm IS NOT NULL")
        self._count("sale_order confirmation date", self._update(
            "sale_order", "confirmation_date", [(new("sale_order", r["id"]), r["date_confirm"]) for r in rows], "date"))
        rows = self.etl.rows("SELECT id, section_id FROM sale_order WHERE section_id IS NOT NULL")
        self._count("sale_order referent", self._update(
            "sale_order", "referent_team_id", [(new("sale_order", r["id"]), new("crm_case_section", r["section_id"])) for r in rows], "int"))

    # ===================================================== invoice lines
    def fix_receivable_products(self):
        """The receivable line that carries a 6.1 product line (PA/2017/0587, PA/2018/0541).

        6.1 put one product line on a customer sub-account (4000305) but posted it on a revenue account. The
        invoices step turned that line into the receivable line and the ledger alignment added its amount to
        another product line of the revenue account. Here: the product goes back on its own line, on the account the
        6.1 entry used; the inflated line gets back its own amount; the receivable line loses the product; the
        split-payment tax lines get the 6.1 base. Balance per account and per partner does not change.
        Returns {6.1 invoice line id: 19 line id} of the restored lines.
        """
        self.env.flush_all()
        self.cr.execute(
            """SELECT l.id FROM account_move_line l JOIN ir_model_data d ON d.model = 'account.move' AND d.res_id = l.move_id
                    AND d.module = 'fo61' AND d.name LIKE 'account\\_invoice\\_%%'
               WHERE l.display_type = 'payment_term' AND l.product_id IS NOT NULL ORDER BY l.id"""
        )
        receivables = self.env["account.move.line"].browse([r[0] for r in self.cr.fetchall()])
        restored = {}
        by_move = {v: k for k, v in self.etl.id_map("account_invoice").items()}
        products = self.etl.id_map("product_variant")
        accounts = self.etl.id_map("account_account")
        for line in receivables:
            move = line.move_id
            old_invoice = by_move.get(move.id)
            sign = -1 if move.move_type in ("out_invoice", "in_refund") else 1
            qty, price, discount = line.quantity, line.price_unit, line.discount
            amount = move.currency_id.round(qty * price * (1 - discount / 100.0))
            products_19 = move.line_ids.filtered(lambda l: l.display_type == "product" and l.id != line.id)
            # the line that received the amount: an alignment line of exactly that amount (account missing in 19),
            # or a product line inflated by it (account already there)
            donors = products_19.filtered(
                lambda l: move.currency_id.is_zero(l.balance - sign * amount) if l.name == ALIGN_LINE
                else move.currency_id.is_zero(l.balance - sign * (l.price_subtotal + amount)))
            # a product line with the same taxes gives the tax tags and the total/untaxed ratio
            models_19 = products_19.filtered(lambda l: l.name != ALIGN_LINE and l.tax_ids == line.tax_ids and l.price_subtotal)
            olds = [
                r for r in self.etl.rows(
                    "SELECT id, name, product_id, account_id, quantity, price_unit, discount FROM account_invoice_line WHERE invoice_id = %s",
                    (old_invoice,))
                if products.get(r["product_id"]) == line.product_id.id and accounts.get(r["account_id"]) == line.account_id.id
            ]
            if len(donors) != 1 or len(olds) != 1 or not models_19:
                self.etl.issue("receivable_product_not_fixed", "account_invoice", old_invoice, move.name,
                               f"riga cliente con prodotto: {len(donors)} righe che ne portano l'importo, {len(olds)} righe 6.1 candidate, "
                               f"{len(models_19)} righe modello con le stesse imposte")
                continue
            donor, old, model = donors, olds[0], models_19[0]
            balance = sign * amount
            ratio = model.price_total / model.price_subtotal
            product_vals = {
                "product_id": line.product_id.id, "product_uom_id": line.product_uom_id.id or model.product_uom_id.id,
                "name": old["name"], "quantity": qty, "price_unit": price, "discount": discount,
                "price_subtotal": amount, "price_total": move.currency_id.round(amount * ratio),
            }
            if donor.name == ALIGN_LINE:
                # 1+2. the alignment line becomes the 6.1 product line (account and balance are already the 6.1 ones)
                restored_id = donor.id
                assignments = ", ".join(f'"{c}" = %s' for c in product_vals)
                self.cr.execute(f"UPDATE account_move_line SET {assignments} WHERE id = %s", (*product_vals.values(), donor.id))  # keys are constants
                where = f"ristabilita al posto della riga «{ALIGN_LINE}» su {donor.account_id.code}"
            else:
                # 1. the inflated revenue line back to its own amount
                self._set_balance(donor.id, sign * donor.price_subtotal)
                # 2. the product line restored on the revenue account, as a copy of the donor line
                columns = [c for c in self._columns("account_move_line") if c != "id"]
                overrides = dict(product_vals, balance=balance, amount_currency=balance, debit=max(balance, 0.0), credit=max(-balance, 0.0),
                                 amount_residual=0.0, amount_residual_currency=0.0)
                select = ", ".join("%s" if c in overrides else f'"{c}"' for c in columns)
                params = [overrides[c] for c in columns if c in overrides]
                self.cr.execute(
                    f'INSERT INTO account_move_line ({", ".join(chr(34) + c + chr(34) for c in columns)}) '  # column names from the catalog
                    f"SELECT {select} FROM account_move_line WHERE id = %s RETURNING id",
                    (*params, donor.id),
                )
                restored_id = self.cr.fetchone()[0]
                where = f"riportata su {donor.account_id.code}; riga «{donor.name}» di nuovo {donor.price_subtotal:.2f}"
            # taxes and tax tags of the restored line: those of the receivable line, tags from a line with the same taxes
            self.cr.execute("DELETE FROM account_move_line_account_tax_rel WHERE account_move_line_id = %s", (restored_id,))
            self.cr.execute("DELETE FROM account_account_tag_account_move_line_rel WHERE account_move_line_id = %s", (restored_id,))
            self.cr.execute(
                """INSERT INTO account_move_line_account_tax_rel (account_move_line_id, account_tax_id)
                   SELECT %s, account_tax_id FROM account_move_line_account_tax_rel WHERE account_move_line_id = %s""",
                (restored_id, line.id))
            self.cr.execute(
                """INSERT INTO account_account_tag_account_move_line_rel (account_move_line_id, account_account_tag_id)
                   SELECT %s, account_account_tag_id FROM account_account_tag_account_move_line_rel WHERE account_move_line_id = %s""",
                (restored_id, model.id))
            # 3. the receivable line without the product
            self.cr.execute("DELETE FROM account_move_line_account_tax_rel WHERE account_move_line_id = %s", (line.id,))
            self.cr.execute(
                """UPDATE account_move_line SET product_id = NULL, product_uom_id = NULL, quantity = 0, price_unit = 0,
                          discount = 0, price_subtotal = 0, price_total = 0 WHERE id = %s""", (line.id,))
            # 4. tax lines on the 6.1 base when 19 left the amount out of it (same account: the balance does not move)
            bases = {round(abs(float(r["base"] or 0)), 2) for r in self.etl.rows(
                "SELECT base FROM account_invoice_tax WHERE invoice_id = %s", (old_invoice,))}
            for tax_line in move.line_ids.filtered(lambda l: l.display_type == "tax" and l.tax_line_id.amount_type == "percent"):
                base = tax_line.tax_base_amount + sign * amount
                if round(abs(tax_line.tax_base_amount), 2) in bases or round(abs(base), 2) not in bases:
                    continue
                self._set_balance(tax_line.id, move.currency_id.round(base * tax_line.tax_line_id.amount / 100.0))
                self.cr.execute("UPDATE account_move_line SET tax_base_amount = %s WHERE id = %s", (base, tax_line.id))
            self.env.invalidate_all()
            self._check_accounts(move)
            restored[old["id"]] = restored_id
            self.etl.issue("receivable_product_fixed", "account_invoice", old_invoice, move.name,
                           f"riga «{old['name']}» {amount:.2f} {where}")
        self._count("receivable line fixed", len(restored))
        return restored

    def _set_balance(self, line_id, balance):
        self.cr.execute(
            """UPDATE account_move_line SET balance = %s, amount_currency = %s, debit = %s, credit = %s WHERE id = %s""",
            (balance, balance, max(balance, 0.0), max(-balance, 0.0), line_id))

    def _columns(self, table):
        self.cr.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s ORDER BY ordinal_position", (table,))
        return [r[0] for r in self.cr.fetchall()]

    def _check_accounts(self, move):
        """The move stays balanced and every account keeps its 6.1 balance (verify step: conti×anno = 0)."""
        target = defaultdict(float)
        old = self.etl.rows(
            """SELECT l.account_id, sum(l.debit - l.credit) AS bal FROM account_move_line l
               JOIN account_invoice i ON i.move_id = l.move_id WHERE i.id = %s GROUP BY 1""",
            ({v: k for k, v in self.etl.id_map("account_invoice").items()}[move.id],))
        for row in old:
            target[self.etl.new_id("account_account", row["account_id"])] += float(row["bal"] or 0)
        current = defaultdict(float)
        for line in move.line_ids:
            current[line.account_id.id] += line.balance
        wrong = {a: round(current[a] - target[a], 2) for a in set(target) | set(current) if abs(current[a] - target[a]) >= 0.005}
        if wrong:
            raise ValueError(f"{move.name}: saldi per conto diversi dal 6.1 dopo la correzione: {wrong}")

    def invoice_lines(self, forced):
        """origin, note, typed discount and repair of the 6.1 lines, on the 19 lines paired by position.

        The invoices step creates the 19 product lines in the 6.1 order and binds only the invoice: the lines pair
        when count and products agree, otherwise only lines with the same product in the same order.
        """
        old_lines = defaultdict(list)
        for row in self.etl.rows(
            """SELECT id, invoice_id, product_id, origin, note, string_discount, price_subtotal FROM account_invoice_line
               ORDER BY invoice_id, sequence, id"""
        ):
            old_lines[row["invoice_id"]].append(row)
        moves = self.etl.id_map("account_invoice")
        self.env.flush_all()
        self.cr.execute(
            """SELECT l.move_id, l.id, l.product_id FROM account_move_line l
               WHERE l.move_id = ANY(%s) AND l.display_type = 'product' AND coalesce(l.name, '') <> %s ORDER BY l.move_id, l.id""",
            (list(moves.values()), ALIGN_LINE),
        )
        new_lines = defaultdict(list)
        for move_id, line_id, product_id in self.cr.fetchall():
            new_lines[move_id].append((line_id, product_id))
        products = self.etl.id_map("product_variant")
        restored = set(forced.values())
        pairs = dict(forced)
        unpaired = 0
        for old, move in moves.items():
            olds = [o for o in old_lines.get(old, []) if o["id"] not in forced]
            news = [n for n in new_lines.get(move, []) if n[0] not in restored]
            if len(olds) == len(news) and all(products.get(o["product_id"], False) == (n[1] or False) for o, n in zip(olds, news)):
                pairs.update({o["id"]: n[0] for o, n in zip(olds, news)})
                continue
            index = 0
            for o in olds:
                if index < len(news) and products.get(o["product_id"], False) == (news[index][1] or False):
                    pairs[o["id"]] = news[index][0]
                    index += 1
                elif o["origin"] or o["note"] or o["string_discount"]:
                    unpaired += 1
                    self.etl.issue("invoice_line_unpaired", "account_invoice_line", o["id"], str(old),
                                   "riga 6.1 senza riga 19 corrispondente: origine/nota/sconto non portati")
        self._count("invoice lines paired", len(pairs))
        self._count("invoice lines unpaired with data", unpaired)
        lines = [line for rows in old_lines.values() for line in rows if line["id"] in pairs]
        self._count("invoice line origin", self._update(
            "account_move_line", "origin", [(pairs[r["id"]], _clean(r["origin"])) for r in lines if _clean(r["origin"])], "varchar"))
        # the note as typed: 6.1 printed its blank lines too
        self._count("invoice line note", self._update(
            "account_move_line", "note", [(pairs[r["id"]], r["note"]) for r in lines if (r["note"] or "").strip()], "text"))
        self._count("invoice line multiple_discount", self._update(
            "account_move_line", "multiple_discount",
            [(pairs[r["id"]], _clean(r["string_discount"])) for r in lines if _clean(r["string_discount"])], "varchar"))
        # why: the 6.1 line amount as printed. 19 recomputes price_subtotal from price × quantity × discount and
        # rounds differently (488,83 against 488,82 on 2026/0408); it is a display column of the posted line, the
        # posted amount is the balance, which stays as it is
        self._count("invoice line price_subtotal 6.1", self._update(
            "account_move_line", "price_subtotal",
            [(pairs[r["id"]], round(float(r["price_subtotal"] or 0), 2)) for r in lines if r["price_subtotal"] is not None], "numeric"))
        # repair: the rule of the 6.1 invoice print (origin «DDT:order» → order by name → the one repair of the order)
        repairs = self.etl.rows(
            """WITH l AS (SELECT il.id, CASE WHEN il.origin LIKE '%%:%%' THEN split_part(il.origin, ':', 2) ELSE il.origin END AS so
                          FROM account_invoice_line il WHERE coalesce(il.origin, '') <> '')
               SELECT l.id, min(r.id) AS repair_id FROM l JOIN sale_order s ON s.name = l.so
               JOIN repair_order r ON r.sale_id = s.id OR r.temp_sale_id = s.id
               GROUP BY l.id HAVING count(DISTINCT r.id) = 1"""
        )
        self._count("invoice line repair", self._update(
            "account_move_line", "repair_order_id",
            [(pairs.get(r["id"]), self.etl.new_id("repair_order", r["repair_id"])) for r in repairs if self.etl.new_id("repair_order", r["repair_id"])],
            "int"))
        self._link_sale_lines(forced, pairs)

    def _link_sale_lines(self, forced, pairs):
        """The order lines of the fixed invoices that the sales step could not link."""
        if not forced:
            return
        rel = self.etl.rows(
            """SELECT r.order_line_id, r.invoice_id AS invoice_line_id FROM sale_order_line_invoice_rel r
               JOIN account_invoice_line il ON il.id = r.invoice_id
               WHERE il.invoice_id IN (SELECT invoice_id FROM account_invoice_line WHERE id = ANY(%s))""",
            (list(forced),),
        )
        values = [(self.etl.new_id("sale_order_line", r["order_line_id"]), pairs[r["invoice_line_id"]])
                  for r in rel if r["invoice_line_id"] in pairs and self.etl.new_id("sale_order_line", r["order_line_id"])]
        if not values:
            return
        self.env.flush_all()
        inserted = psycopg2.extras.execute_values(
            self.cr._obj,
            "INSERT INTO sale_order_line_invoice_rel (order_line_id, invoice_line_id) VALUES %s ON CONFLICT DO NOTHING RETURNING 1",
            values, fetch=True)
        lines = self.env["sale.order.line"].browse({v[0] for v in values})
        lines.invalidate_recordset(["invoice_lines"])
        lines.modified(["invoice_lines"])
        self.env.flush_all()
        self._count("sale line ↔ invoice line linked", len(inserted))

    def purchase_lines(self):
        rows = self.etl.rows("SELECT id, string_discount FROM purchase_order_line WHERE coalesce(trim(string_discount), '') <> ''")
        self._count("purchase line multiple_discount", self._update(
            "purchase_order_line", "multiple_discount",
            [(self.etl.new_id("purchase_order_line", r["id"]), _clean(r["string_discount"])) for r in rows], "varchar"))

    def stock_moves(self):
        rows = self.etl.rows("SELECT id, note, balance FROM stock_move WHERE coalesce(note, '') <> '' OR balance")
        new = self.etl.new_id
        self._count("stock move note", self._update(
            "stock_move", "note", [(new("stock_move", r["id"]), r["note"].strip()) for r in rows if (r["note"] or "").strip()], "text"))
        self._count("stock move delivery_balance S", self._update(
            "stock_move", "delivery_balance", [(new("stock_move", r["id"]), True) for r in rows if r["balance"]], "bool"))

    # ============================================================== labels
    def labels(self):
        prefix = f"account.{self.env.company.id}_"
        names = {}
        for tax in self.etl.rows(
            """SELECT t.description, t.name, (SELECT value FROM ir_translation tr WHERE tr.name = 'account.tax,name'
                   AND tr.res_id = t.id AND tr.lang = 'it_IT' AND coalesce(tr.value, '') <> '' LIMIT 1) AS name_it
               FROM account_tax t ORDER BY t.id"""
        ):
            names.setdefault(tax["description"], tax)
        count = 0
        for xmlid, description in TAX_LABELS.items():
            tax = self.env.ref(prefix + xmlid, raise_if_not_found=False)
            src = names.get(description)
            if not tax or not src:
                continue
            tax.with_context(lang="en_US").invoice_label = src["name"].strip()
            tax.with_context(lang="it_IT").invoice_label = (src["name_it"] or src["name"]).strip()
            count += 1
        self._count("tax invoice_label", count)
        # Italian names of the units: the 6.1 translation of the unit with the most lines mapped onto each 19 unit
        usage = self.etl.rows(
            """SELECT u.id, u.name, (SELECT value FROM ir_translation tr WHERE tr.name = 'product.uom,name' AND tr.res_id = u.id
                   AND tr.lang = 'it_IT' AND coalesce(tr.value, '') <> '' LIMIT 1) AS name_it,
                      (SELECT count(*) FROM account_invoice_line l WHERE l.uos_id = u.id)
                    + (SELECT count(*) FROM sale_order_line l WHERE l.product_uom = u.id) AS used
               FROM product_uom u ORDER BY used DESC, u.id"""
        )
        seen, count = set(), 0
        for unit in usage:
            target = self.etl.new_id("product_uom", unit["id"])
            if not target or target in seen or not unit["used"]:
                continue
            seen.add(target)
            if not unit["name_it"]:
                continue
            record = self.env["uom.uom"].with_context(lang="it_IT").browse(target)
            if record.name != unit["name_it"]:
                self.etl.issue("uom_renamed", "product_uom", unit["id"], unit["name"], f"it_IT «{record.name}» → «{unit['name_it']}»")
                record.name = unit["name_it"]
                count += 1
        self._count("uom it_IT renamed", count)

    # ===================================================== 6.1 names, both languages
    def legacy_names(self):
        """The 6.1 names in en_US and it_IT on the 19 records that took their place.

        The 6.1 prints did not all use the same language: invoice and purchase order came out with the en_US texts
        («PCE», «60 Days - Same day of Month», «FREEPORT»), quotation and delivery note with the Italian ones («Pz»,
        «PORTO FRANCO»). With en_US not active, an ORM write in it_IT overwrites en_US too, so both keys are written
        here in SQL, after every other write of this step.
        why: plain SQL on the translated name columns of master data, the documents are not touched
        """
        usage = {
            r["id"]: r["used"] for r in self.etl.rows(
                """SELECT u.id, (SELECT count(*) FROM account_invoice_line l WHERE l.uos_id = u.id)
                             + (SELECT count(*) FROM sale_order_line l WHERE l.product_uom = u.id) AS used FROM product_uom u""")
        }
        specs = [
            # (6.1 model, 6.1 table, 6.1 field, 19 table, 19 column, html)
            ("account.payment.term", "account_payment_term", "name", "account_payment_term", "name", False),
            ("account.payment.term", "account_payment_term", "note", "account_payment_term", "note", True),
            ("product.uom", "product_uom", "name", "uom_uom", "name", False),
            ("stock.journal", "stock_journal", "name", "stock_picking_transport_reason", "name", False),
            ("stock.picking.carriage_condition", "stock_picking_carriage_condition", "name", "stock_picking_transport_condition", "name", False),
            ("stock.picking.goods_description", "stock_picking_goods_description", "name", "stock_picking_goods_appearance", "name", False),
            ("stock.picking.transportation_condition", "stock_picking_transportation_condition", "name", "stock_picking_transport_method", "name", False),
            # the referent of the quotation: it_IT «Simona Virgili», en_US «Simona Virgili 0734-673043»
            ("crm.case.section", "crm_case_section", "name", "crm_team", "name", False),
        ]
        self.env.flush_all()
        for model61, table61, field61, table19, column19, html in specs:
            translations = defaultdict(dict)
            for tr in self.etl.rows(
                "SELECT res_id, lang, value FROM ir_translation WHERE name = %s AND type = 'model' AND coalesce(value, '') <> '' ORDER BY id",
                (f"{model61},{field61}",),
            ):
                translations[tr["res_id"]][tr["lang"]] = tr["value"]
            rows = self.etl.rows(f"SELECT id, {field61} AS src FROM {table61} ORDER BY id")  # constant names
            if table61 == "product_uom":
                rows.sort(key=lambda r: (-usage.get(r["id"], 0), r["id"]))
            done, count = set(), 0
            for row in rows:
                target = self.etl.new_id(table61, row["id"])
                if not target or target in done or (table61 == "product_uom" and not usage.get(row["id"])):
                    continue
                done.add(target)
                values = {}
                for lang in ("en_US", "it_IT"):
                    text = (translations[row["id"]].get(lang) or row["src"] or "").strip()
                    if text and html:
                        text = "<p>" + "<br>".join(escape(part) for part in text.split("\n")) + "</p>"
                    if text:
                        values[lang] = text
                if not values:
                    continue
                self.cr.execute(
                    f"UPDATE {table19} SET {column19} = coalesce({column19}, '{{}}'::jsonb) || %s::jsonb "  # constant names
                    f"WHERE id = %s AND {column19} IS DISTINCT FROM coalesce({column19}, '{{}}'::jsonb) || %s::jsonb",
                    (json.dumps(values), target, json.dumps(values)),
                )
                count += self.cr.rowcount
            self._count(f"{table19}.{column19} 6.1 names", count)
        # the Italian split payment note stays (quotation); en_US gets the 6.1 note the invoice printed
        for fp in self.etl.rows("SELECT id, name, note FROM account_fiscal_position WHERE coalesce(note, '') <> '' ORDER BY id"):
            if fp["name"] != SPLIT_PAYMENT and fp["name"] not in OWN_FISCAL_POSITIONS:
                continue
            target = self.etl.new_id("account_fiscal_position", fp["id"])
            if not target:
                continue
            text = "<p>" + "<br>".join(escape(part) for part in fp["note"].strip().split("\n")) + "</p>"
            self.cr.execute(
                "UPDATE account_fiscal_position SET note = jsonb_set(coalesce(note, '{}'::jsonb), '{en_US}', to_jsonb(%s::text)) "
                "WHERE id = %s AND note->>'en_US' IS DISTINCT FROM %s",
                (text, target, text),
            )
            self._count("account_fiscal_position.note 6.1 en_US", self.cr.rowcount)
        self.env.invalidate_all()

    # =================================================== tax lines, 6.1 order
    def tax_line_order(self):
        """The order of the 6.1 tax lines (``account_invoice_tax`` by sequence, id) as ``sequence`` of the 19 tax lines.

        The invoice print lists the taxes in this order (on split payment invoices 22v17 came first on 7.064 of
        7.587). Lines pair by amount: the 6.1 amount and the 19 balance have opposite signs on sales.
        why: plain SQL on the display order of posted tax lines; amounts and accounts are not touched
        """
        old = defaultdict(list)
        for row in self.etl.rows("SELECT invoice_id, amount FROM account_invoice_tax ORDER BY invoice_id, sequence, id"):
            old[row["invoice_id"]].append(round(float(row["amount"] or 0), 2))
        moves = {o: n for o, n in self.etl.id_map("account_invoice").items() if len(old.get(o, ())) > 1}
        self.env.flush_all()
        self.cr.execute(
            """SELECT l.move_id, l.id, l.balance, m.move_type FROM account_move_line l JOIN account_move m ON m.id = l.move_id
               WHERE l.move_id = ANY(%s) AND l.display_type = 'tax' ORDER BY l.move_id, l.id""",
            (list(moves.values()),),
        )
        new = defaultdict(list)
        for move_id, line_id, balance, move_type in self.cr.fetchall():
            sign = -1 if move_type in ("out_invoice", "in_refund") else 1
            new[move_id].append((line_id, round(float(balance) * sign, 2)))
        pairs = []
        for old_id, move_id in moves.items():
            free = list(new.get(move_id, []))
            for rank, amount in enumerate(old[old_id], start=1):
                match = next((n for n in free if abs(n[1] - amount) < 0.005), None)
                if match:
                    free.remove(match)
                    pairs.append((match[0], rank))
        self._count("tax line 6.1 order", self._update("account_move_line", "sequence", pairs, "int"))

    def bank_print_names(self):
        """6.1 bank_name of the accounts (free text, e.g. «BANCA DI CREDITO COOPERATIVO PIC»), printed on quotations."""
        rows = self.etl.rows("SELECT id, bank_name FROM res_partner_bank WHERE coalesce(bank_name, '') <> '' ORDER BY id")
        self._count("res.partner.bank print_bank_name", self._update(
            "res_partner_bank", "print_bank_name",
            [(self.etl.new_id("res_partner_bank", r["id"]), r["bank_name"].strip()) for r in rows], "varchar"))

    def sale_line_notes(self):
        """The 6.1 line notes as typed, blank lines included, under the description of the 19 order line.

        The sales and purchases steps appended the stripped note: the 6.1 prints showed each line of the note, so
        a note made of line breaks only or starting/ending with them printed blank lines that moved the rest of the
        page (sales: 231 notes of line breaks only, 2.401 with them around; purchases: 537 starting with one).
        Only lines still holding the text written by those steps are changed.
        why: plain SQL on the description of order lines, without the onchange/recompute of the ORM write
        """
        for table in ("sale_order_line", "purchase_order_line"):
            rows = self.etl.rows(
                f"""SELECT id, name, notes FROM {table}
                    WHERE coalesce(notes, '') <> '' AND notes <> btrim(notes, E' \\t\\r\\n')"""  # constant names
            )
            targets = {r["id"]: self.etl.new_id(table, r["id"]) for r in rows}
            self.env.flush_all()
            self.cr.execute(
                f"SELECT id, name FROM {table} WHERE id = ANY(%s) AND display_type IS NULL",  # constant names
                (list(filter(None, targets.values())),),
            )
            current = dict(self.cr.fetchall())
            pairs = []
            for r in rows:
                target = targets[r["id"]]
                if target not in current:
                    continue
                name = (r["name"] or "").strip() or "/"
                notes = r["notes"].strip()
                if notes and notes in name:
                    continue
                written = f"{name}\n{notes}" if notes else name
                if current[target] == written:
                    pairs.append((target, f"{name}\n{r['notes']}"))
            self._count(f"{table} notes as typed", self._update(table, "name", pairs, "text"))

    def repair_notes(self):
        """note_riparazione as typed: the repair quotation prints its line breaks, leading and trailing ones too.

        why: plain SQL on a text field of the repair, the repairs step had stripped it
        """
        rows = self.etl.rows(
            """SELECT id, note_riparazione FROM repair_order
               WHERE coalesce(note_riparazione, '') <> '' AND note_riparazione <> btrim(note_riparazione, E' \t\r\n')"""
        )
        self._count("repair note as typed", self._update(
            "repair_order", "repair_note", [(self.etl.new_id("repair_order", r["id"]), r["note_riparazione"]) for r in rows], "text"))

    def picking_addresses(self):
        """6.1 address_id of the picking: the customer address the delivery note prints under the customer name."""
        rows = self.etl.rows("SELECT id, address_id FROM stock_picking WHERE address_id IS NOT NULL")
        self._count("picking customer address", self._update(
            "stock_picking", "customer_address_id",
            [(self.etl.new_id("stock_picking", r["id"]), self.etl.new_id("res_partner_address", r["address_id"])) for r in rows], "int"))

    def delivery_note_recipients(self):
        """The recipient of the outgoing delivery notes is the 6.1 customer of the picking (``partner_id``).

        The pickings step took the partner of the sale order, or the owner of the delivery address: on 2.750 delivery
        notes that is not the customer the 6.1 delivery note printed (2.711 on the sale order partner, 39 on another
        company, e.g. a Siemens lab inside ASL 3 Pescara).
        why: plain SQL on the recipient of done delivery notes, the shipping address stays the delivery address
        """
        rows = self.etl.rows(
            """SELECT id, partner_id FROM stock_picking
               WHERE type = 'out' AND partner_id IS NOT NULL AND coalesce(ddt_number, '') <> '' ORDER BY id"""
        )
        pickings = {r["id"]: self.etl.new_id("stock_picking", r["id"]) for r in rows}
        self.env.flush_all()
        self.cr.execute("SELECT id, delivery_note_id FROM stock_picking WHERE id = ANY(%s) AND delivery_note_id IS NOT NULL",
                        (list(filter(None, pickings.values())),))
        notes = dict(self.cr.fetchall())
        pairs = [(notes.get(pickings[r["id"]]), self.etl.new_id("res_partner", r["partner_id"])) for r in rows if notes.get(pickings[r["id"]])]
        pairs = [(note, partner) for note, partner in pairs if partner]
        # one delivery note can hold several 6.1 pickings: the first one decides, as on the print
        first = {}
        for note, partner in pairs:
            first.setdefault(note, partner)
        self._count("delivery note recipient", self._update("stock_delivery_note", "partner_id", list(first.items()), "int"))

    def contact_addresses(self):
        """6.1 addresses of type «contact» with a street of their own (e.g. «MAGAZZINO ECONOMALE, VIA GUERRI, 11»).

        In 19 a child of type contact takes the address of its company, so they printed the company address on the
        delivery notes. They become «other» addresses with their 6.1 street, zip and city.
        why: plain SQL on 4 address partners, to avoid the address sync of res.partner.write
        """
        rows = self.etl.rows(
            """SELECT id, street, street2, zip, city FROM res_partner_address
               WHERE type = 'contact' AND coalesce(street, '') <> '' ORDER BY id"""
        )
        self.env.flush_all()
        count = 0
        for r in rows:
            target = self.etl.new_id("res_partner_address", r["id"])
            if not target:
                continue
            self.cr.execute(
                """UPDATE res_partner SET type = 'other', street = %s, street2 = %s, zip = %s, city = %s
                   WHERE id = %s AND parent_id IS NOT NULL AND type = 'contact'
                     AND coalesce(street, '') IS DISTINCT FROM %s""",
                (_clean(r["street"]), _clean(r["street2"]), _clean(r["zip"]), _clean(r["city"]), target, _clean(r["street"]) or ""),
            )
            count += self.cr.rowcount
        self.env.invalidate_all()
        self._count("contact addresses with their own street", count)
