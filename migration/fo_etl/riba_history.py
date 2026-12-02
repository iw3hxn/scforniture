"""Step «riba_history»: the 6.1 Ri.Ba. slips (riba_distinta) as OCA l10n_it_riba_oca slips, history only.

6.1 shape (measured on the 01/12/2026 dump): 177 slips, 1.861 lines, 1.893 links line → invoice due date
(riba_distinta_move_line); 1.852 lines have their acceptance entry, none has an accreditation or past-due entry
(sbf_config credits the bank outside the slip), the last slip is 26/210 of 13/10/2026.

What the step does
- riba.slip ← riba_distinta: name, configuration (bound by step «complete» as riba_configurazione_<id>), user,
  dates and state as in 6.1 (cancel / accepted / paid);
- riba.slip.line ← riba_distinta_line: customer, debtor bank (the customer account at the 6.1 RiBa bank, created by
  step «complete»), due date, acceptance account, acceptance entry (already migrated by step «moves»), state;
  payment_id = the 19 line that closed the acceptance line (bank entry at the due date), when it is reconciled;
- riba.slip.move.line ← riba_distinta_move_line: the 19 due-date line of the invoice and the amount.

No journal entry is created or changed: the entries are those of steps «invoices», «moves» and «reconcile».
Idempotent: slips and lines carry the fo61 xmlids riba_distinta_<id> / riba_distinta_line_<id>.
"""

import logging
from collections import defaultdict

from .common import QUIET
from .reconcile import ReconcileStep

_logger = logging.getLogger("fo_etl")

SLIP_STATE = {"draft": "draft", "accepted": "accepted", "paid": "paid", "unsolved": "past_due", "cancel": "cancel"}
LINE_STATE = {"draft": "draft", "confirmed": "confirmed", "accepted": "confirmed", "paid": "paid",
              "unsolved": "past_due", "cancel": "cancel"}


class RibaHistoryStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env

    def run(self):
        slips = self.etl.rows("SELECT * FROM riba_distinta ORDER BY id")
        lines = self.etl.rows("SELECT * FROM riba_distinta_line ORDER BY distinta_id, id")
        links = self.etl.rows(
            """SELECT r.id, r.riba_line_id, r.amount, r.move_line_id, l.move_id, l.account_id, l.debit, l.credit, l.date_maturity
               FROM riba_distinta_move_line r LEFT JOIN account_move_line l ON l.id = r.move_line_id ORDER BY r.id"""
        )
        self.slips(slips)
        self.lines(slips, lines, links)

    # ------------------------------------------------------------------ slips
    def slips(self, slips):
        users = self.etl.id_map("res_users")
        admin = users.get(1) or self.env.ref("base.user_admin").id
        items = []
        for s in slips:
            config = self.etl.new_id("riba_configurazione", s["config"])
            if not config:
                self.etl.issue("riba_config_missing", "riba_distinta", s["id"], s["name"], f"configurazione 6.1 {s['config']} non migrata")
            items.append((s["id"], {
                "name": s["name"],
                "config_id": config,
                "user_id": users.get(s["user_id"], admin),
                "company_id": self.env.company.id,
                "date_created": s["date_created"],
                "date_accepted": s["date_accepted"],
                "date_credited": s["date_accreditation"],
                "date_paid": s["date_paid"],
                "date_past_due": s["date_unsolved"],
                "registration_date": s["date_accepted"] or s["date_created"],
                "state": SLIP_STATE.get(s["state"], "draft"),
            }))
        self.etl.create_batch("riba_distinta", "riba.slip", items, context=QUIET)

    # ------------------------------------------------------------------ lines
    def _due_line_map(self, links):
        """{6.1 aml id: 19 aml id} for the invoice due dates in the slips, paired like step «reconcile» does."""
        rows = [r for r in links if r["move_id"]]
        step = ReconcileStep(self.etl)
        step._lines_cache = defaultdict(list)
        for row in self.etl.rows(
            """SELECT l.id, l.move_id, l.account_id, l.debit, l.credit, l.date_maturity, a.type AS kind
               FROM account_move_line l JOIN account_account a ON a.id = l.account_id
               WHERE l.move_id = ANY(%s) ORDER BY l.id""",
            (list({r["move_id"] for r in rows}),),
        ):
            step._lines_cache[row["move_id"]].append(row)
        return step._line_map([{**r, "id": r["move_line_id"]} for r in rows])

    def _debtor_bank(self, partner_id, bank61):
        """The customer account at the 6.1 RiBa bank (step «complete» creates it from ABI/CAB when missing)."""
        bank = self.etl.new_id("res_bank", bank61)
        if not partner_id or not bank:
            return False
        partner = self.env["res.partner"].browse(partner_id).commercial_partner_id
        account = self.env["res.partner.bank"].with_context(active_test=False).search(
            [("partner_id", "in", (partner | partner.child_ids).ids), ("bank_id", "=", bank)], limit=1)
        return account.id

    def _payment_line(self, acceptance_move, account_id):
        """19 line that closed the acceptance line on the RiBa account (the bank entry at the due date)."""
        line = acceptance_move.line_ids.filtered(lambda l: l.account_id.id == account_id and l.debit)[:1]
        if not line or not line.reconciled:
            return False
        counterpart = line.matched_credit_ids.credit_move_id | line.matched_debit_ids.debit_move_id
        return counterpart.sorted("date")[-1:].id or False

    def lines(self, slips, lines, links):
        slip_state = {s["id"]: s["state"] for s in slips}
        due_map = self._due_line_map(links)
        links_by_line = defaultdict(list)
        for link in links:
            links_by_line[link["riba_line_id"]].append(link)
        Move = self.env["account.move"]
        items = []
        sequence = defaultdict(int)
        done = self.etl.id_map("riba_distinta_line")
        for row in lines:
            sequence[row["distinta_id"]] += 1
            if row["id"] in done:
                continue
            slip = self.etl.new_id("riba_distinta", row["distinta_id"])
            if not slip:
                self.etl.issue("riba_slip_missing", "riba_distinta_line", row["id"], "", f"distinta 6.1 {row['distinta_id']} non migrata")
                continue
            partner = self.etl.new_id("res_partner", row["partner_id"])
            account = self.etl.new_id("account_account", row["acceptance_account_id"])
            acceptance = Move.browse(self.etl.new_id("account_move", row["acceptance_move_id"]))
            if row["acceptance_move_id"] and not acceptance:
                self.etl.issue("riba_acceptance_missing", "riba_distinta_line", row["id"], "", f"scrittura di accettazione 6.1 {row['acceptance_move_id']} non migrata")
            state = LINE_STATE.get(row["state"], "draft")
            if slip_state[row["distinta_id"]] == "cancel":
                state = "cancel"  # 6.1 left the lines of a cancelled slip in draft; 19 cancels them with the slip
            move_lines = []
            for link in links_by_line[row["id"]]:
                new_line = due_map.get(link["move_line_id"])
                if not link["move_id"]:
                    # 6.1 kept the amount of a due date whose journal item was deleted later (ON DELETE SET NULL)
                    self.etl.issue("riba_due_line_deleted_61", "riba_distinta_move_line", link["id"], "",
                                   f"in 6.1 la scadenza della riga di distinta {row['id']} non esiste più; importo {link['amount']} tenuto senza scadenza")
                elif not new_line:
                    self.etl.issue("riba_due_line_missing", "riba_distinta_move_line", link["id"], "",
                                   f"scadenza 6.1 {link['move_line_id']} (registrazione {link['move_id']}) senza riga 19, importo {link['amount']}")
                move_lines.append((0, 0, {"move_line_id": new_line or False, "amount": float(link["amount"] or 0)}))
            debtor_bank = self._debtor_bank(partner, row["bank_riba_id"])
            if not debtor_bank:
                # the customer's RiBa bank changed after this slip: 19 has an account only at today's bank
                self.etl.issue("riba_debtor_bank_missing", "riba_distinta_line", row["id"], "",
                               f"cliente {row['partner_id']} senza conto 19 alla banca RiBa 6.1 {row['bank_riba_id']}: banca del debitore vuota")
            items.append((row["id"], {
                "slip_id": slip,
                "sequence": sequence[row["distinta_id"]],
                "partner_id": partner,
                "bank_id": debtor_bank,
                "due_date": row["due_date"],
                "acceptance_account_id": account,
                "acceptance_move_id": acceptance.id or False,
                "past_due_move_id": self.etl.new_id("account_move", row["unsolved_move_id"]),
                "credit_move_id": self.etl.new_id("account_move", row["accreditation_move_id"]),
                "payment_id": self._payment_line(acceptance, account) if acceptance and state == "paid" else False,
                "state": state,
                "move_line_ids": move_lines,
            }))
        self.etl.create_batch("riba_distinta_line", "riba.slip.line", items, context=QUIET)
        _logger.info("riba_history: %s slips, %s lines", len(slips), len(items))
