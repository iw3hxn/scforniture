"""Step «reconcile»: the 6.1 reconciliations (payments ↔ invoices, Ri.Ba., compensations) redone in 19.

6.1 shape (measured on the 01/12/2026 dump): 57.904 lines in 14.611 full reconciliations, 31 lines in 10 partial
ones; 191 groups mix different accounts (customer/supplier compensation, other accounts).

6.1 line → 19 line
- entries (step «moves», invoices imported as entries): same order of creation, line by line;
- invoices: the 6.1 lines on the invoice account (receivable/payable) ↔ the 19 «payment_term» lines, paired on
  (due date, amount) first, then by order.

A group is reconciled per 19 account: 19 reconciles only lines of one account. A part that does not balance to
zero stays partially reconciled and is reported («reconcile_unbalanced»): the residual then differs from 6.1.
"""

import logging
from collections import defaultdict

from .common import QUIET

_logger = logging.getLogger("fo_etl")


class ReconcileStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env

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
            for old in rows:
                if old["id"] in result:
                    continue
                account = self.etl.new_id("account_account", old["account_id"])
                balance = round(float((old["debit"] or 0) - (old["credit"] or 0)), 2)
                same = [n for n in others19 if n.account_id.id == account]
                match = next((n for n in same if round(n.balance, 2) == balance), None) or (same[0] if len(same) == 1 else None)
                if match:
                    result[old["id"]] = match.id
                    others19.remove(match)
        return result

    def _all_lines(self, move61):
        if move61 not in self._lines_cache:
            return []
        return self._lines_cache[move61]

    def run(self):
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
            missing = [r["id"] for r in rows if r["id"] not in line_map]
            if missing:
                self.etl.issue("reconcile_line_missing", "account_move_reconcile", rec, "", f"{len(missing)} righe 6.1 non trovate nella 19 (es. {missing[:3]})")
            lines = Line.browse([line_map[r["id"]] for r in rows if r["id"] in line_map]).filtered(lambda l: not l.reconciled)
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
