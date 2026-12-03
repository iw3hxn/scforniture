"""Step «moves»: every 6.1 journal entry that is not an invoice — bank, cash, Ri.Ba., F24, payroll, VAT settlement.

6.1 shape (measured on the 01/12/2026 dump): 36.737 entries outside invoices; 18 in draft.

Left to the «closings» step (fo_etl/closings.py), which migrates them with their OCA fiscal year closing:
- the year-end closings CHIU (balance sheet), C-EC (P&L), UT-PE (result → equity) of every year;
- the OPEJ reopening of 1 January when it mirrors the CHIU of the day before (same total).
The other OPEJ entries are real movements and are migrated: the 2014 initial load (OPEJ--/2014/0001 dated
31/12/2014, OPEJ--/2014/0004) and the adjustment OPEJ--/2014/0003 of 2017.

Lines are copied 1:1 (account, partner, debit, credit, label, due date), in 6.1 order: the reconcile step maps
6.1 lines to 19 lines by that order. The partner of a line on a partner sub-account comes from the line, or else
from the sub-account itself (6.1 ir_property): deduced, not invented.
"""

import logging
from collections import defaultdict

from odoo import Command

from .common import QUIET

_logger = logging.getLogger("fo_etl")

CLOSING_JOURNALS = ("CHIU", "C-EC", "UT-PE")
BATCH = 300


class MoveStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.year = etl.options.get("year")

    def _excluded(self):
        rows = self.etl.rows(
            """SELECT m.id, m.name, j.code, m.date, (SELECT sum(debit) FROM account_move_line l WHERE l.move_id = m.id) AS total
               FROM account_move m JOIN account_journal j ON j.id = m.journal_id
               WHERE j.code IN ('CHIU', 'C-EC', 'UT-PE', 'OPEJ')"""
        )
        closing_totals = {(r["date"].year, round(float(r["total"] or 0), 2)) for r in rows if r["code"] == "CHIU"}
        excluded = set()
        for r in rows:
            if r["code"] in CLOSING_JOURNALS:
                excluded.add(r["id"])
            elif r["code"] == "OPEJ" and r["date"].month == 1 and r["date"].day == 1 \
                    and (r["date"].year - 1, round(float(r["total"] or 0), 2)) in closing_totals:
                excluded.add(r["id"])
        return excluded

    def _subaccount_partners(self):
        """6.1 partner sub-account → partner, from the partner properties."""
        result = {}
        for row in self.etl.rows(
            """SELECT res_id, value_reference FROM ir_property
               WHERE name IN ('property_account_receivable', 'property_account_payable')
                 AND res_id LIKE 'res.partner,%%' AND value_reference LIKE 'account.account,%%'"""
        ):
            account = int(row["value_reference"].split(",")[1])
            partner = int(row["res_id"].split(",")[1])
            result.setdefault(account, partner)
        return result

    def run(self):
        excluded = self._excluded()
        where = "AND extract(year FROM m.date) = %s" if self.year else ""
        moves = self.etl.rows(
            f"""SELECT m.*, j.code AS journal_code FROM account_move m JOIN account_journal j ON j.id = m.journal_id
                WHERE NOT EXISTS (SELECT 1 FROM account_invoice i WHERE i.move_id = m.id) {where}
                ORDER BY m.date, m.id""",
            (self.year,) if self.year else None,
        )
        done = self.etl.id_map("account_move")
        moves = [m for m in moves if m["id"] not in excluded and m["id"] not in done]
        if not moves:
            return
        sub_partner = self._subaccount_partners()
        self.env.cr.execute("SELECT journal_id, name FROM account_move WHERE name IS NOT NULL AND name <> '/'")
        self._used_names = set(self.env.cr.fetchall())
        lines = defaultdict(list)
        for line in self.etl.rows(
            """SELECT l.*, a.type AS account_kind FROM account_move_line l JOIN account_account a ON a.id = l.account_id
               WHERE l.move_id = ANY(%s) ORDER BY l.move_id, l.id""",
            ([m["id"] for m in moves],),
        ):
            lines[line["move_id"]].append(line)
        for start in range(0, len(moves), BATCH):
            chunk = moves[start:start + BATCH]
            self._create(chunk, lines, sub_partner)
            if self.etl.options.get("commit"):
                self.env.cr.commit()  # resumable batch by batch
            _logger.info("moves %s: %s/%s", self.year or "all", start + len(chunk), len(moves))

    def _partner(self, line, sub_partner):
        old = line["partner_id"]
        if not old and line["account_kind"] in ("receivable", "payable"):
            old = sub_partner.get(line["account_id"])
        return self.etl.new_id("res_partner", old)

    def _create(self, chunk, lines, sub_partner):
        items = []
        for move in chunk:
            move_lines = lines.get(move["id"], [])
            if not move_lines:
                self.etl.issue("move_empty", "account_move", move["id"], move["name"], "scrittura senza righe: saltata")
                continue
            items.append((move["id"], {
                "move_type": "entry",
                "journal_id": self.etl.new_id("account_journal", move["journal_id"]),
                "date": move["date"],
                "ref": (move["ref"] or "").strip() or False,
                "narration": move.get("narration") or False,
                "line_ids": [
                    Command.create({
                        "account_id": self.etl.new_id("account_account", line["account_id"]),
                        "partner_id": self._partner(line, sub_partner),
                        "name": (line["name"] or "/").strip() or "/",
                        "debit": float(line["debit"] or 0),
                        "credit": float(line["credit"] or 0),
                        "date_maturity": line["date_maturity"] or move["date"],
                    })
                    for line in move_lines
                ],
            }))
        records = self.etl.create_batch("account_move", "account.move", items, context=dict(QUIET, check_move_validity=False))
        by_old = dict(zip([old for old, _vals in items], records))
        to_post = self.env["account.move"]
        for move in chunk:
            record = by_old.get(move["id"])
            if not record:
                continue
            name = (move["name"] or "").strip()
            if name and name != "/":
                key = (record.journal_id.id, name)
                if key in self._used_names:
                    # why: 19 wants unique numbers per journal; 6.1 has duplicates («ccr-2015-04/1» twice in CCRBC)
                    self.etl.issue("move_name_duplicate", "account_move", move["id"], name, f"numero già usato nel registro: diventa «{name} [{move['id']}]»")
                    name = f"{name} [{move['id']}]"
                    key = (record.journal_id.id, name)
                self._used_names.add(key)
                record.name = name
            if move["state"] == "posted":
                to_post |= record
            if abs(sum(record.line_ids.mapped("balance"))) >= 0.005:
                self.etl.issue("move_unbalanced", "account_move", move["id"], move["name"], f"sbilanciata di {sum(record.line_ids.mapped('balance')):.2f} in 6.1")
        to_post.with_context(**QUIET).action_post()
        self.env.flush_all()
        self.etl.stamp("account_move", "account.move", [(old, rec.id) for old, rec in by_old.items()])
