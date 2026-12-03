"""Step «reconcile»: the 6.1 reconciliations (payments ↔ invoices, Ri.Ba., compensations) redone in 19.

6.1 shape (measured on the 01/12/2026 dump): 57.904 lines in 14.611 full reconciliations, 31 lines in 10 partial
ones; 191 groups mix different accounts (customer/supplier compensation, other accounts).

6.1 line → 19 line
- entries (step «moves», invoices imported as entries): same order of creation, line by line;
- invoices: the 6.1 lines on the invoice account (receivable/payable) ↔ the 19 «payment_term» lines, paired on
  (due date, amount) first, then by order.

A group is reconciled per 19 account: 19 reconciles only lines of one account. A part that does not balance to
zero stays partially reconciled and is reported («reconcile_unbalanced»): the residual then differs from 6.1.

Open items, line by line against 6.1 (03/12/2026, partite_aperte_61_19.md):
- 6.1 reconciled also lines of accounts that are not partner accounts («FATTURE DA RICEVERE» 1800400010: 952 lines
  of 1.077). The 19 accounts of current assets/liabilities where 6.1 reconciled at least a quarter of the lines
  become reconcilable here, before the groups, so that their groups close as in 6.1. Bank, cash and tax accounts
  stay as they are: in 19 a bank is matched with its statement, not reconciled;
- 6.1 books one move line per invoice account; 19 can split it in several invoice lines (FA-2022-0044: 832,00 in
  6.1 = 800,00 + 32,00 CPA in 19). A 6.1 line that matches no single 19 line takes all the 19 lines of its account
  in the move when their sum is the same (``extra_map``);
- the 2015-2016 split-payment invoices (SSP-*) were booked in 6.1 on 4800050055C030, not on the customer: in 19 the
  invoice has one customer due line per 6.1 line, with sum zero. They were never open items in 6.1: their lines
  are reconciled with each other.
"""

import logging
from collections import defaultdict

from .common import QUIET

_logger = logging.getLogger("fo_etl")


class ReconcileStep:
    # share of reconciled lines from which a non-partner 6.1 account is a reconciliation account
    RECONCILED_SHARE = 0.25

    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.extra_map = {}  # 6.1 line → several 19 lines (one 6.1 invoice line split in 19)

    def _line_map(self, old_lines):
        """{6.1 aml id: 19 aml id} for the given 6.1 lines."""
        by_move = defaultdict(list)
        for row in old_lines:
            by_move[row["move_id"]].append(row)
        moves61 = list(by_move)
        invoices = {r["move_id"]: r for r in self.etl.rows("SELECT id, move_id, account_id FROM account_invoice WHERE move_id = ANY(%s)", (moves61,))}
        result = {}
        Move = self.env["account.move"]
        for move61, rows in by_move.items():
            invoice = invoices.get(move61)
            new_move = Move.browse(self.etl.new_id("account_invoice", invoice["id"]) if invoice else self.etl.new_id("account_move", move61))
            if not new_move:
                continue
            all61 = self._all_lines(move61)
            if not invoice or new_move.move_type == "entry":
                new_lines = new_move.line_ids.sorted("id")
                if len(new_lines) == len(all61):
                    result.update({old["id"]: new.id for old, new in zip(all61, new_lines)})
                continue
            # invoice: pair the 6.1 lines on the invoice account with the 19 due-date lines
            # 6.1 lets the entry use another partner sub-account than the invoice's (FA-2025-0460: 4000F359 vs
            # 4000221): every receivable/payable line of the entry is a due-date line
            terms61 = [r for r in all61 if r["kind"] in ("receivable", "payable")]
            terms19 = list(new_move.line_ids.filtered(lambda l: l.display_type == "payment_term").sorted(lambda l: (l.date_maturity or new_move.date, l.id)))
            for old in sorted(terms61, key=lambda r: (r["date_maturity"] or new_move.date, r["id"])):
                balance = round(float((old["debit"] or 0) - (old["credit"] or 0)), 2)
                match = next((n for n in terms19 if round(n.balance, 2) == balance and n.date_maturity == old["date_maturity"]), None) \
                    or next((n for n in terms19 if round(n.balance, 2) == balance), None) \
                    or (terms19[0] if terms19 else None)
                if match:
                    result[old["id"]] = match.id
                    terms19.remove(match)
            # other reconciled lines of an invoice («fatture da ricevere» 1800400010, costs): same account and amount
            others19 = list(new_move.line_ids.filtered(lambda l: l.display_type != "payment_term"))
            pending = [r for r in rows if r["id"] not in result]
            for account61 in {r["account_id"] for r in pending}:
                account = self.etl.new_id("account_account", account61)
                old_acc = [r for r in all61 if r["account_id"] == account61]
                same = [n for n in others19 if n.account_id.id == account]
                groups = {self._rec_of(r) for r in pending if r["account_id"] == account61}
                # 6.1 and 19 split the invoice differently on this account (one 6.1 line = 800,00 + 32,00 CPA in 19,
                # or several 6.1 lines on fewer 19 lines): the whole account of the move goes to the reconciliation
                if len(old_acc) != len(same) and len(same) > 1 and len(groups) == 1 \
                        and {r["id"] for r in old_acc} <= {r["id"] for r in pending} \
                        and round(sum(float((r["debit"] or 0) - (r["credit"] or 0)) for r in old_acc), 2) == round(sum(n.balance for n in same), 2):
                    first, *rest = old_acc
                    self.extra_map[first["id"]] = [n.id for n in same]
                    self.extra_map.update({r["id"]: [] for r in rest})
                    for n in same:
                        others19.remove(n)
            for old in pending:
                if old["id"] in self.extra_map:
                    continue
                account = self.etl.new_id("account_account", old["account_id"])
                balance = round(float((old["debit"] or 0) - (old["credit"] or 0)), 2)
                same = [n for n in others19 if n.account_id.id == account]
                match = next((n for n in same if round(n.balance, 2) == balance), None) or (same[0] if len(same) == 1 else None)
                if match:
                    result[old["id"]] = match.id
                    others19.remove(match)
        return result

    @staticmethod
    def _rec_of(row):
        return row.get("rec") or row.get("reconcile_id") or row.get("reconcile_partial_id")

    def _all_lines(self, move61):
        if move61 not in self._lines_cache:
            return []
        return self._lines_cache[move61]

    def _reconcilable_accounts(self):
        """Make reconcilable the 19 current asset/liability accounts that 6.1 reconciled (see module docstring)."""
        tax_accounts = set(self.env["account.tax.repartition.line"].with_context(active_test=False).search([]).account_id.ids)
        accounts = self.env["account.account"]
        for row in self.etl.rows(
            """SELECT a.id, a.code, count(*) AS n, count(coalesce(l.reconcile_id, l.reconcile_partial_id)) AS rec
               FROM account_move_line l JOIN account_account a ON a.id = l.account_id
               WHERE a.type NOT IN ('receivable', 'payable') GROUP BY a.id, a.code
               HAVING count(coalesce(l.reconcile_id, l.reconcile_partial_id)) > 0"""
        ):
            account = self.env["account.account"].browse(self.etl.new_id("account_account", row["id"]))
            if account and not account.reconcile and account.id not in tax_accounts \
                    and account.account_type in ("asset_current", "liability_current") and row["rec"] >= self.RECONCILED_SHARE * row["n"]:
                accounts |= account
        if accounts:
            _logger.info("reconcile: accounts made reconcilable as in 6.1: %s", ", ".join(accounts.mapped("code")))
            accounts.write({"reconcile": True})

    def _net_unbooked_invoices(self):
        """SSP-2015/2016: customer due lines of an invoice that 6.1 booked on another account, reconciled together."""
        invoices = [r["id"] for r in self.etl.rows(
            """SELECT i.id FROM account_invoice i JOIN account_account a ON a.id = i.account_id
               WHERE a.type NOT IN ('receivable', 'payable')""")]
        moves = self.env["account.move"].browse([m for m in (self.etl.new_id("account_invoice", i) for i in invoices) if m])
        Line = self.env["account.move.line"].with_context(**QUIET)
        for move in moves:
            open_lines = move.line_ids.filtered(lambda l: l.account_id.reconcile and not l.reconciled)
            for (account, partner), part in open_lines.grouped(lambda l: (l.account_id, l.partner_id)).items():
                if len(part) < 2 or round(sum(part.mapped("amount_residual")), 2):
                    continue
                try:
                    with self.env.cr.savepoint():
                        Line.browse(part.ids).reconcile()
                except Exception as error:
                    self.etl.issue("reconcile_failed", "account_invoice", move.name, account.code, str(error).splitlines()[0][:160])

    def run(self):
        self._reconcilable_accounts()
        old_lines = self.etl.rows(
            """SELECT id, move_id, account_id, debit, credit, date_maturity, coalesce(reconcile_id, reconcile_partial_id) AS rec,
                      reconcile_id IS NULL AS partial
               FROM account_move_line WHERE coalesce(reconcile_id, reconcile_partial_id) IS NOT NULL"""
        )
        moves = list({r["move_id"] for r in old_lines})
        self._lines_cache = defaultdict(list)
        for row in self.etl.rows(
            """SELECT l.id, l.move_id, l.account_id, l.debit, l.credit, l.date_maturity, a.type AS kind
               FROM account_move_line l JOIN account_account a ON a.id = l.account_id
               WHERE l.move_id = ANY(%s) ORDER BY l.id""",
            (moves,),
        ):
            self._lines_cache[row["move_id"]].append(row)
        line_map = self._line_map(old_lines)
        groups = defaultdict(list)
        for row in old_lines:
            groups[(row["rec"], row["partial"])].append(row)
        Line = self.env["account.move.line"].with_context(**QUIET)
        done = 0
        for (rec, partial), rows in groups.items():
            missing = [r["id"] for r in rows if r["id"] not in line_map and r["id"] not in self.extra_map]
            if missing:
                self.etl.issue("reconcile_line_missing", "account_move_reconcile", rec, "", f"{len(missing)} righe 6.1 non trovate nella 19 (es. {missing[:3]})")
            ids = [line_map[r["id"]] for r in rows if r["id"] in line_map]
            ids += [i for r in rows for i in self.extra_map.get(r["id"], ())]
            lines = Line.browse(ids).filtered(lambda l: not l.reconciled)
            for account, part in lines.grouped("account_id").items():
                if len(part) < 2 or not account.reconcile:
                    continue
                try:
                    with self.env.cr.savepoint():
                        part.reconcile()
                except Exception as error:  # isolate one group, report it, go on
                    self.etl.issue("reconcile_failed", "account_move_reconcile", rec, account.code, str(error).splitlines()[0][:160])
                    continue
                residual = round(sum(part.mapped("amount_residual")), 2)
                if residual and not partial:
                    self.etl.issue("reconcile_unbalanced", "account_move_reconcile", rec, account.code, f"residuo {residual:+.2f} sul conto {account.code}")
            done += 1
            if done % 1000 == 0:
                _logger.info("reconcile: %s/%s", done, len(groups))
                if self.etl.options.get("commit"):
                    self.env.cr.commit()
        self._net_unbooked_invoices()
