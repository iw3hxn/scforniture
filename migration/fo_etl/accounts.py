"""Step «accounts»: the client's chart of accounts (decision A, Carlo 01/12/2026) and the journals.

6.1 shape (measured on the 01/12/2026 dump):
- 10-digit chart, TeamSystem style; 363 non-partner accounts carry movements;
- one sub-account per partner: 1.125 receivable under «1400 CREDITI V/CLIENTI», 1.737 payable under
  «4000 DEBITI V/FORNITORI» → in 19 one receivable and one payable account, the partner is on the line;
- 51 journals; OPEJ/CHIU/C-EC/UT-PE are opening and closing journals (Odoo computes those balances).

Only accounts that are used (movements, journals, taxes, product/category properties) are migrated.
The 19 Italian chart stays loaded for taxes and tax report tags; its accounts unused at the end are archived
by the taxes step.
"""

import re

from .common import QUIET

# 6.1 account_account_type.code → 19 account_type for the P&L and memo accounts
PL_TYPES = {
    "income": "income",
    "account_type_correction_income": "income",
    "expense": "expense",
    "account_type_correction_expense": "expense",
    "account_type_memo": "off_balance",
}

# journal type 6.1 → 19
JOURNAL_TYPES = {
    "sale": "sale",
    "sale_refund": "sale",
    "purchase": "purchase",
    "purchase_refund": "purchase",
    "bank": "bank",
    "cash": "cash",
    "general": "general",
    "situation": "general",
}


def balance_sheet_type(code, user_type):
    """19 account_type of a balance sheet account, from the TeamSystem code ranges and the 6.1 user type."""
    group = code[:2]
    if user_type in ("bank", "cash") or group == "24":  # 24 = cash and banks in the TeamSystem chart
        return "asset_cash"
    if group in ("03", "04", "06", "07"):  # intangible/tangible assets and their depreciation funds
        return "asset_fixed"
    if group == "09":  # financial fixed assets
        return "asset_non_current"
    if group == "26":  # accrued income and prepaid expenses
        return "asset_prepayments"
    if group < "28":
        return "asset_current"
    if group == "28":  # equity
        return "equity"
    if group in ("30", "31", "34"):  # provisions, TFR, long-term bank loans
        return "liability_non_current"
    return "liability_current"


class AccountStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.company = self.env.company

    def run(self):
        self.partner_accounts()
        self.accounts()
        self.journals()
        self.unaffected_earnings()

    def unaffected_earnings(self):
        """2800450005 UTILE DI ESERCIZIO becomes the 19 «current year earnings» account.

        6.1 closes every year into it (UT-PE); Odoo computes the undistributed result on the equity_unaffected
        account instead, and the allocation entries of 6.1 (utile → riserve) post on 2800450005: with this switch
        the account shows the same balance as in 6.1 every year. Only one such account per company.
        """
        accounts = self.env["account.account"]
        target = accounts.search([("code", "=", "2800450005")], limit=1)
        current = accounts.search([("account_type", "=", "equity_unaffected"), ("company_ids", "in", self.company.id)])
        if target and current != target:
            (current - target).account_type = "equity"
            target.account_type = "equity_unaffected"

    def partner_accounts(self):
        """One 19 receivable and one payable account; every 6.1 partner sub-account maps onto them."""
        made = {}
        for kind, code, name, atype in (
            ("receivable", "1400", "CREDITI V/CLIENTI", "asset_receivable"),
            ("payable", "4000", "DEBITI V/FORNITORI", "liability_payable"),
        ):
            account = self.env["account.account"].search([("code", "=", code), ("company_ids", "in", self.company.id)], limit=1)
            if not account:
                account = self.env["account.account"].create({"code": code, "name": name, "account_type": atype, "reconcile": True})
            made[kind] = account
            self.env["ir.default"].set("res.partner", f"property_account_{kind}_id", account.id, company_id=self.company.id)
        done = self.etl.id_map("account_account")
        pairs = []
        for row in self.etl.rows("SELECT a.id, a.code, a.name, a.type, p.code AS parent FROM account_account a LEFT JOIN account_account p ON p.id = a.parent_id WHERE a.type IN ('receivable', 'payable')"):
            if row["id"] in done:
                continue
            pairs.append((row["id"], made[row["type"]].id))
            if (row["type"], row["parent"]) not in (("receivable", "1400"), ("payable", "4000")):
                self.etl.issue("partner_account_parent", "account_account", row["id"], f"{row['code']} {row['name']}", f"sottoconto {row['type']} sotto il mastro {row['parent']}: mappato su {made[row['type']].code}")
        self.etl.bind("account_account", "account.account", pairs)

    def _used_accounts(self):
        return self.etl.rows(
            """SELECT a.id, a.code, a.name, a.type, a.reconcile, a.active, t.code AS user_type
               FROM account_account a JOIN account_account_type t ON t.id = a.user_type
               WHERE a.type NOT IN ('view', 'receivable', 'payable')
                 AND (EXISTS (SELECT 1 FROM account_move_line l WHERE l.account_id = a.id)
                      OR EXISTS (SELECT 1 FROM account_invoice_line l WHERE l.account_id = a.id)
                      OR a.id IN (SELECT default_debit_account_id FROM account_journal UNION SELECT default_credit_account_id FROM account_journal)
                      OR a.id IN (SELECT account_collected_id FROM account_tax UNION SELECT account_paid_id FROM account_tax)
                      OR 'account.account,' || a.id IN (SELECT value_reference FROM ir_property WHERE value_reference LIKE 'account.account,%%'))
               ORDER BY a.code"""
        )

    def accounts(self):
        existing = {a.code: a.id for a in self.env["account.account"].with_context(active_test=False).search([("company_ids", "in", self.company.id)])}
        items, pairs = [], []
        done = self.etl.id_map("account_account")
        for row in self._used_accounts():
            if row["id"] in done:
                continue
            code = row["code"].strip()
            if not re.fullmatch(r"[A-Za-z0-9.]+", code):
                # why: 19 accepts only letters, digits and dots in a code («4100050005-NONUSARE»)
                clean = re.sub(r"[^A-Za-z0-9.]", "", code)
                self.etl.issue("account_code_cleaned", "account_account", row["id"], f"{code} {row['name']}", f"codice → {clean}")
                code = clean
            if code in existing:
                # a 19 Italian chart account with the same code: reuse it (none expected: 6 vs 10 digits)
                pairs.append((row["id"], existing[code]))
                self.etl.issue("account_code_reused", "account_account", row["id"], f"{code} {row['name']}", "codice già presente nel piano 19: riusato")
                continue
            # why: the code range decides balance sheet vs P&L; the 6.1 user type is not reliable
            # (2400050027 BANCA CREDEM is typed «memo» in 6.1)
            # why: no «off_balance» in 19 — 6.1 mixes its memo accounts (5500130025 FIDEJUS.) with ordinary accounts
            # in the same entry, which 19 refuses for off-balance accounts; the code range decides
            if code[:2] < "58":
                atype = balance_sheet_type(code, row["user_type"])
            else:
                atype = PL_TYPES.get(row["user_type"], "expense")
            if row["user_type"] == "receivable":
                # 6.1 «receivable» user type on non-partner accounts (Ri.Ba. portfolio, SBF banks, suspended VAT)
                atype = "asset_receivable" if code.startswith("15") else atype
            items.append((row["id"], {
                "code": code,
                "name": row["name"].strip(),
                "account_type": atype,
                # why: 19 requires reconcile on receivable/payable; 6.1 reconcile flag kept otherwise
                "reconcile": row["reconcile"] or atype in ("asset_receivable", "liability_payable"),
                # why: 19 refuses to post on an archived account; 6.1 archived accounts still carry history.
                # They are archived again by the closing step, after the documents.
                "active": True,
            }))
            if not row["active"]:
                self.etl.issue("account_to_archive", "account_account", row["id"], f"{code} {row['name']}", "archiviato in 6.1: da archiviare dopo l'import dei documenti")
        done = self.etl.id_map("account_account")
        self.etl.bind("account_account", "account.account", [p for p in pairs if p[0] not in done])
        self.etl.create_batch("account_account", "account.account", items, context=QUIET)

    def journals(self):
        rows = self.etl.rows(
            """SELECT j.*, (SELECT count(*) FROM account_move m WHERE m.journal_id = j.id) AS moves
               FROM account_journal j ORDER BY j.id"""
        )
        accounts = self.env["account.account"]
        existing_codes = {j.code: j for j in self.env["account.journal"].with_context(active_test=False).search([("company_id", "=", self.company.id)])}
        items = []
        for row in rows:
            if self.etl.new_id("account_journal", row["id"]):
                continue
            if not row["moves"] and not row["active"]:
                continue
            jtype = JOURNAL_TYPES[row["type"]]
            account = accounts.browse(self.etl.new_id("account_account", row["default_debit_account_id"] or row["default_credit_account_id"]))
            if jtype in ("bank", "cash") and account.account_type != "asset_cash":
                # why: 19 wants a bank/cash account on bank/cash journals; Ri.Ba. portfolio and «PAGATO …» journals
                # post on receivable or advance accounts in 6.1, so they become miscellaneous journals
                self.etl.issue("journal_type_changed", "account_journal", row["id"], f"{row['code']} {row['name']}", f"{jtype} → general: conto {account.code} non è un conto banca")
                jtype = "general"
            code = row["code"].strip()[:5]
            clash = existing_codes.get(code)
            if clash and not row["moves"]:
                # an empty 6.1 journal with a 19 twin (STJ stock journal): use the 19 one
                self.etl.bind("account_journal", "account.journal", [(row["id"], clash.id)])
                continue
            if clash:
                # the 19 Italian chart creates INV/BILL/MISC/BNK1/CSH1…: rename the 19 one, keep the 6.1 code
                clash.code = f"Z{clash.id}"[:5]
                if not self.env["account.move"].search_count([("journal_id", "=", clash.id)], limit=1):
                    clash.action_archive()
                clash.flush_recordset()
            vals = {
                "name": row["name"].strip(),
                "code": code,
                "type": jtype,
                "default_account_id": account.id or False,
                "active": True,
            }
            if row["type"] in ("sale_refund", "purchase_refund"):
                vals["refund_sequence"] = False
            items.append((row["id"], vals))
        self.etl.create_batch("account_journal", "account.journal", items, context=QUIET)
