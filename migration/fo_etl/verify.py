"""Step «verify»: fidelity to the cent between 6.1 and 19 (rule 26). Read only; always rolled back.

Four comparisons, written to the report directory:
- verify_accounts.tsv: movement per account and year (6.1 accounts mapped onto 19), every posted entry included:
  the year-end closings and reopenings (C-EC, UT-PE, CHIU, OPEJ) are migrated by the «closings» step;
- verify_closings.tsv: the closing entries per year and journal (count, total debit, 19 entry linked to its OCA
  fiscal year closing);
- verify_partners.tsv: movement per partner and year on receivable/payable;
- verify_residuals.tsv: residual of every open/paid invoice (6.1 ``residual`` vs 19 ``amount_residual``).
Only differences ≥ 0,01 € are listed; the log prints the totals.
"""

import csv
import importlib
import logging
import os
from collections import defaultdict

from odoo.exceptions import UserError

from .moves import MoveStep

_logger = logging.getLogger("fo_etl")


class VerifyStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.out = etl.options.get("report_dir") or "."

    def _write(self, name, header, rows):
        path = os.path.join(self.out, name)
        with open(path, "w", newline="") as fh:
            writer = csv.writer(fh, delimiter="\t")
            writer.writerow(header)
            writer.writerows(rows)
        return path

    def _closings(self):
        """Closing/reopening entries of 6.1 vs their 19 twins: same journal, date, number, total, linked closing."""
        closing_moves = MoveStep(self.etl)._excluded()
        moves = self.etl.id_map("account_move")
        rows = []
        checked = 0
        for row in self.etl.rows(
            """SELECT m.id, m.name, m.date, j.code, (SELECT sum(debit) FROM account_move_line l WHERE l.move_id = m.id) AS total
               FROM account_move m JOIN account_journal j ON j.id = m.journal_id WHERE m.id = ANY(%s) ORDER BY m.date, j.code""",
            (list(closing_moves),),
        ):
            move = self.env["account.move"].browse(moves.get(row["id"]))
            total61 = round(float(row["total"] or 0), 2)
            if not move:
                rows.append([row["date"], row["code"], row["name"], f"{total61:.2f}", "", "non migrata"])
                continue
            checked += 1
            total19 = round(sum(move.line_ids.mapped("debit")), 2)
            problems = []
            if abs(total19 - total61) >= 0.01:
                problems.append(f"totale {total19 - total61:+.2f}")
            if move.journal_id.code != row["code"] or move.date != row["date"] or move.name != row["name"] or move.state != "posted":
                problems.append(f"{move.journal_id.code} {move.date} {move.name} {move.state}")
            if not move.fyc_id:
                problems.append("senza chiusura OCA")
            if problems:
                rows.append([row["date"], row["code"], row["name"], f"{total61:.2f}", f"{total19:.2f}", "; ".join(problems)])
        self._write("verify_closings.tsv", ["data", "registro", "numero", "totale 6.1", "totale 19", "differenza"], rows)
        _logger.info("verify closings: %s entries, %s differ", checked, len(rows))

    def _check_statement_signs(self):
        """Prepayments are an asset: the fixed module (OCA/l10n-italy#5377, oca_pr) must be the one loaded.

        With the upstream module the balance sheet shows the 2024 prepayments negative (-3.144,73) and assets minus
        liabilities off by 6.289,46, without any other error: the travaso stops here instead.
        """
        # why: run.py imports this file before the addons path is set up, so the module is looked up once the registry is
        # loaded, from the folder that won in the addons path
        financial_statements = importlib.import_module("odoo.addons.l10n_it_financial_statements_report.models.account_account")
        if "asset_prepayments" in financial_statements.ACCOUNT_TYPES_NEGATIVE_SIGN:
            raise UserError(
                f"l10n_it_financial_statements_report loaded from {financial_statements.__file__}: prepayments have the "
                "negative sign. Put fornitureospedaliere/oca_pr before l10n-italy in the addons_path."
            )

    def run(self):
        self._check_statement_signs()
        # every posted 6.1 entry, closings included: since the «closings» step each one has its 19 twin
        self._closings()
        sub_partner = MoveStep(self.etl)._subaccount_partners()
        acc = self.etl.id_map("account_account")
        codes = {a.id: a.code for a in self.env["account.account"].with_context(active_test=False).search([])}

        # ---- per account and year
        self._partner_accounts = set(self.env["account.account"].with_context(active_test=False).search(
            [("account_type", "in", ("asset_receivable", "liability_payable"))]).ids)
        old = defaultdict(float)
        old_partner = defaultdict(float)
        for row in self.etl.rows(
            """SELECT l.account_id, extract(year FROM m.date)::int AS y, l.partner_id, a.type,
                      sum(l.debit - l.credit) AS bal
               FROM account_move_line l JOIN account_move m ON m.id = l.move_id JOIN account_account a ON a.id = l.account_id
               WHERE m.state = 'posted'
               GROUP BY 1, 2, 3, 4"""
        ):
            new_acc = acc.get(row["account_id"])
            old[(new_acc, row["y"])] += float(row["bal"] or 0)
            # same population on both sides: the accounts that are receivable/payable in 19
            # (1500050005 EFFETTI IN PORTAFOGLIO is «other» in 6.1, receivable in 19)
            if new_acc in self._partner_accounts:
                partner = row["partner_id"] or sub_partner.get(row["account_id"])
                old_partner[(self.etl.new_id("res_partner", partner) or None, new_acc, row["y"])] += float(row["bal"] or 0)
        self.env.cr.execute(
            """SELECT l.account_id, extract(year FROM l.date)::int, p.commercial_partner_id, a.account_type, sum(l.balance)
               FROM account_move_line l JOIN account_account a ON a.id = l.account_id
               LEFT JOIN res_partner p ON p.id = l.partner_id
               WHERE l.parent_state = 'posted' GROUP BY 1, 2, 3, 4"""
        )
        new = defaultdict(float)
        new_partner = defaultdict(float)
        for account, year, partner, atype, bal in self.env.cr.fetchall():
            new[(account, year)] += float(bal or 0)
            if atype in ("asset_receivable", "liability_payable"):
                new_partner[(partner, account, year)] += float(bal or 0)
        rows = []
        for key in sorted(set(old) | set(new), key=lambda k: (k[1] or 0, codes.get(k[0], ""))):
            diff = round(new.get(key, 0.0) - old.get(key, 0.0), 2)
            if abs(diff) >= 0.01:
                rows.append([key[1], codes.get(key[0], key[0]), f"{old.get(key, 0.0):.2f}", f"{new.get(key, 0.0):.2f}", f"{diff:+.2f}"])
        self._write("verify_accounts.tsv", ["anno", "conto", "6.1", "19", "differenza"], rows)
        _logger.info("verify accounts: %s (account, year) pairs, %s differ", len(set(old) | set(new)), len(rows))

        # ---- per partner and year (commercial partner on the 19 side)
        commercial = {p.id: p.commercial_partner_id.id for p in self.env["res.partner"].with_context(active_test=False).search([])}
        old_c = defaultdict(float)
        for (partner, account, year), bal in old_partner.items():
            old_c[(commercial.get(partner, partner) if partner else None, account, year)] += bal
        names = {p.id: p.name for p in self.env["res.partner"].with_context(active_test=False).search([("parent_id", "=", False)])}
        rows = []
        for key in sorted(set(old_c) | set(new_partner), key=lambda k: (k[2] or 0, names.get(k[0]) or "")):
            diff = round(new_partner.get(key, 0.0) - old_c.get(key, 0.0), 2)
            if abs(diff) >= 0.01:
                rows.append([key[2], names.get(key[0], key[0]), codes.get(key[1], key[1]), f"{old_c.get(key, 0.0):.2f}", f"{new_partner.get(key, 0.0):.2f}", f"{diff:+.2f}"])
        self._write("verify_partners.tsv", ["anno", "partner", "conto", "6.1", "19", "differenza"], rows)
        _logger.info("verify partners: %s (partner, account, year), %s differ", len(set(old_c) | set(new_partner)), len(rows))

        # ---- residual per invoice
        rows = []
        inv_map = self.etl.id_map("account_invoice")
        moves = {m.id: m for m in self.env["account.move"].browse(list(inv_map.values()))}
        checked = 0
        for inv in self.etl.rows("SELECT id, number, type, residual, amount_total FROM account_invoice WHERE state IN ('open', 'paid')"):
            move = moves.get(inv_map.get(inv["id"]))
            if not move:
                rows.append([inv["number"], inv["type"], f"{float(inv['residual'] or 0):.2f}", "", "non migrata"])
                continue
            checked += 1
            if move.move_type == "entry":
                residual19 = abs(sum(move.line_ids.filtered(lambda l: l.account_id.account_type in ("asset_receivable", "liability_payable")).mapped("amount_residual")))
            else:
                residual19 = move.amount_residual
            diff = round(residual19 - abs(float(inv["residual"] or 0)), 2)
            if abs(diff) >= 0.01:
                rows.append([inv["number"], inv["type"], f"{float(inv['residual'] or 0):.2f}", f"{residual19:.2f}", f"{diff:+.2f}"])
        self._write("verify_residuals.tsv", ["fattura", "tipo", "residuo 6.1", "residuo 19", "differenza"], rows)
        _logger.info("verify residuals: %s invoices, %s differ", checked, len(rows))
