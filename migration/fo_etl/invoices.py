"""Step «invoices»: customer and vendor invoices and credit notes, as 19 documents (rule 26).

6.1 shape (measured on the 01/12/2026 dump): 29.528 invoices, 103.675 lines, all EUR, 2014 → 2026;
29.256 rounded globally (the 19 company setting), 272 per line; 863 with 2+ receivable/payable lines (Ri.Ba. and
instalments); 113 with an accounting date in another year than the invoice date.

How
- lines: product, account, quantity, price, discount, taxes (TaxStep.line_taxes); 19 computes tax and totals;
- the 6.1 number becomes the 19 name; ``sequence.mixin.constraint_start_date`` is set to the cut-over day so the
  historical numbers («SALDO 2014 …» dated 2015) pass the year check, while new documents are still checked;
- the receivable/payable lines get the 6.1 due dates and amounts (instalments) before posting;
- every invoice is compared with 6.1: untaxed, tax, total and the receivable/payable total; any difference is an
  issue «total_mismatch» with the cents, nothing is forced.

Run per year: ``--year 2014``.
"""

import logging
from collections import defaultdict

from odoo import Command
from odoo.exceptions import UserError, ValidationError

from .common import QUIET
from .taxes import TaxStep

_logger = logging.getLogger("fo_etl")

MOVE_TYPES = {"out_invoice": "out_invoice", "out_refund": "out_refund", "in_invoice": "in_invoice", "in_refund": "in_refund"}
FLIPPED = {"out_invoice": "out_refund", "out_refund": "out_invoice", "in_invoice": "in_refund", "in_refund": "in_invoice"}
CUT_OVER = "2026-12-02"
BATCH = 200


def _clean(value):
    value = (value or "").strip()
    return value or False


class InvoiceStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.taxes = TaxStep(etl)
        self.year = etl.options.get("year")

    def run(self):
        self.env["ir.config_parameter"].set_param("sequence.mixin.constraint_start_date", CUT_OVER)
        where = "WHERE extract(year FROM coalesce(i.date_invoice, i.create_date)) = %s" if self.year else ""
        invoices = self.etl.rows(
            f"""SELECT i.*, m.date AS move_date, m.name AS move_number
                FROM account_invoice i LEFT JOIN account_move m ON m.id = i.move_id
                {where} ORDER BY i.date_invoice, i.id""",
            (self.year,) if self.year else None,
        )
        done = self.etl.id_map("account_invoice")
        invoices = [inv for inv in invoices if inv["id"] not in done]
        if not invoices:
            return
        ids = [inv["id"] for inv in invoices]
        lines = defaultdict(list)
        for line in self.etl.rows("SELECT * FROM account_invoice_line WHERE invoice_id = ANY(%s) ORDER BY invoice_id, sequence, id", (ids,)):
            lines[line["invoice_id"]].append(line)
        line_taxes = defaultdict(list)
        for row in self.etl.rows(
            "SELECT r.invoice_line_id, r.tax_id FROM account_invoice_line_tax r JOIN account_invoice_line l ON l.id = r.invoice_line_id WHERE l.invoice_id = ANY(%s)",
            (ids,),
        ):
            line_taxes[row["invoice_line_id"]].append(row["tax_id"])
        terms = defaultdict(list)
        for row in self.etl.rows(
            """SELECT i.id AS invoice_id, l.date_maturity, l.debit, l.credit
               FROM account_invoice i JOIN account_move_line l ON l.move_id = i.move_id AND l.account_id = i.account_id
               WHERE i.id = ANY(%s) ORDER BY l.date_maturity, l.id""",
            (ids,),
        ):
            terms[row["invoice_id"]].append(row)
        ledger = defaultdict(lambda: defaultdict(float))
        for row in self.etl.rows(
            """SELECT i.id AS invoice_id, l.account_id, sum(l.debit - l.credit) AS balance
               FROM account_invoice i JOIN account_move_line l ON l.move_id = i.move_id
               WHERE i.id = ANY(%s) GROUP BY 1, 2""",
            (ids,),
        ):
            ledger[row["invoice_id"]][self.etl.new_id("account_account", row["account_id"])] += float(row["balance"] or 0)
        self.ledger = ledger
        for start in range(0, len(invoices), BATCH):
            chunk = invoices[start:start + BATCH]
            self._create(chunk, lines, line_taxes, terms)
            if self.etl.options.get("commit"):
                self.env.cr.commit()  # one batch at a time: a re-run resumes after the last committed batch
            _logger.info("invoices %s: %s/%s", self.year or "all", start + len(chunk), len(invoices))

    # ----------------------------------------------------------------- build
    def _vals(self, inv, lines, line_taxes, term_rows):
        kind = "sale" if inv["type"].startswith("out") else "purchase"
        # The 6.1 entry decides the document type: 19 refuses negative totals, and 6.1 posts an invoice on a refund
        # journal as a credit note (FA-2015-0279: vendor bill 1.171,20 with the supplier in debit).
        ledger_sign = sum(float((r["debit"] or 0) - (r["credit"] or 0)) for r in term_rows)
        expects_debit = inv["type"] in ("out_invoice", "in_refund")
        negate = float(inv["amount_total"] or 0) < 0
        flip = bool(ledger_sign) and (ledger_sign > 0) != expects_debit
        if flip or negate:
            self.etl.issue(
                "invoice_type_from_entry", "account_invoice", inv["id"], inv["number"] or "",
                f"{inv['type']} totale {inv['amount_total']}, scrittura {ledger_sign:+.2f}: importata come {FLIPPED[inv['type']] if flip else inv['type']}"
                + (" con quantità di segno opposto" if negate else ""),
            )
        partner = self.etl.new_id("res_partner_address", inv["address_invoice_id"]) or self.etl.new_id("res_partner", inv["partner_id"])
        invoice_lines = []
        for line in lines:
            taxes = self.taxes.line_taxes(kind, line_taxes.get(line["id"], []))
            invoice_lines.append(Command.create({
                "sequence": line["sequence"] or 10,
                "product_id": self.etl.new_id("product_variant", line["product_id"]),
                "name": line["name"] or "/",
                "account_id": self.etl.new_id("account_account", line["account_id"]),
                "quantity": -(line["quantity"] or 0.0) if negate else (line["quantity"] or 0.0),
                "product_uom_id": self.etl.line_uom(line["uos_id"], line["product_id"], self.etl.new_id("product_variant", line["product_id"])),
                "price_unit": line["price_unit"] or 0.0,
                "discount": line["discount"] or 0.0,
                "tax_ids": [Command.set(taxes.ids)],
            }))
        vals = {
            "move_type": FLIPPED[inv["type"]] if flip else MOVE_TYPES[inv["type"]],
            "journal_id": self.etl.new_id("account_journal", inv["journal_id"]),
            "partner_id": partner,
            "invoice_date": inv["date_invoice"],
            # a 6.1 draft may have no date at all: its creation day
            "date": inv["move_date"] or inv["date_invoice"] or inv["create_date"].date(),
            "invoice_date_due": inv["date_due"] or inv["date_invoice"],
            "ref": (_clean(inv["supplier_invoice_number"]) or _clean(inv["reference"])) if kind == "purchase" else _clean(inv["name"]),
            "payment_reference": _clean(inv["reference"]) if kind == "sale" else False,
            "invoice_origin": _clean(inv["origin"]),
            "narration": inv["comment"] or False,
            "invoice_user_id": self.etl.new_id("res_users", inv["user_id"]),
            "l10n_it_cig": _clean(inv["cig"]),
            "l10n_it_cup": _clean(inv["cup"]),
            "invoice_line_ids": invoice_lines,
        }
        if not vals["invoice_date"]:
            vals.pop("invoice_date")
            vals.pop("invoice_date_due")
        return vals

    def _set_terms(self, move, term_rows):
        """Mirror the 6.1 receivable/payable lines (instalments) on the draft move."""
        term_lines = move.line_ids.filtered(lambda l: l.display_type == "payment_term")
        if len(term_rows) <= 1 or len(term_lines) != 1:
            if term_rows and term_lines:
                term_lines.with_context(skip_invoice_sync=True).date_maturity = term_rows[0]["date_maturity"]
            return
        line = term_lines
        commands = []
        for index, row in enumerate(term_rows):
            balance = float((row["debit"] or 0) - (row["credit"] or 0))
            vals = {"date_maturity": row["date_maturity"], "balance": balance, "amount_currency": balance}
            commands.append(Command.update(line.id, vals) if index == 0 else Command.create(dict(
                vals,
                account_id=line.account_id.id,
                partner_id=line.partner_id.id,
                display_type="payment_term",
                name=line.name,
            )))
        move.with_context(skip_invoice_sync=True).write({"line_ids": commands})

    def _create(self, chunk, lines, line_taxes, terms):
        by_old = {}
        fallback = []
        for inv in chunk:
            number = _clean(inv["number"]) or _clean(inv["internal_number"]) or _clean(inv["move_number"])
            try:
                with self.env.cr.savepoint():
                    # one at a time: a multi-create can lose the receivable/payable line (FA-2015-0256)
                    move = self.etl.create_batch(
                        "account_invoice", "account.move",
                        [(inv["id"], self._vals(inv, lines[inv["id"]], line_taxes, terms.get(inv["id"], [])))],
                        context=dict(QUIET, check_move_validity=False),
                    )
            except (UserError, ValidationError) as error:
                self.etl.id_map("account_invoice").pop(inv["id"], None)
                if inv["state"] in ("open", "paid"):
                    fallback.append((inv, number, str(error)))
                    by_old[inv["id"]] = self.env["account.move"]
                else:
                    self.etl.issue("invoice_skipped", "account_invoice", inv["id"], number or "", f"bozza/annullata non importabile: {str(error).splitlines()[0][:160]}")
                continue
            by_old[inv["id"]] = move
            if inv["state"] in ("open", "paid"):
                try:
                    with self.env.cr.savepoint():
                        self._set_terms(move, terms.get(inv["id"], []))
                        self._align(move, inv)
                        move.name = number
                        # skip_invoice_sync: posting must not recompute the lines aligned on the 6.1 ledger
                        move.with_context(**QUIET, skip_invoice_sync=True).action_post()
                except (UserError, ValidationError) as error:
                    fallback.append((inv, number, str(error)))
            elif inv["state"] == "cancel":
                if number:
                    move.name = number
                move.button_cancel()
        for inv, number, error in fallback:
            by_old[inv["id"]] = self._as_entry(inv, number, by_old[inv["id"]], error)
        self.env.flush_all()
        # restamp: posting rewrote write_date
        self.etl.stamp("account_invoice", "account.move", [(inv["id"], by_old[inv["id"]].id) for inv in chunk if by_old.get(inv["id"])])
        self._compare([inv for inv in chunk if inv["id"] not in {f[0]["id"] for f in fallback}], by_old, terms)

    def _as_entry(self, inv, number, draft, error):
        """Fallback: an invoice 19 cannot hold (a vendor bill on a customer account…) becomes the 6.1 entry as is."""
        if draft:
            xmlid = self.env["ir.model.data"].search([("module", "=", "fo61"), ("name", "=", f"account_invoice_{inv['id']}")])
            xmlid.unlink()
            self.etl.id_map("account_invoice").pop(inv["id"], None)
            draft.with_context(force_delete=True).unlink()
        partner = self.etl.new_id("res_partner", inv["partner_id"])
        rows = self.etl.rows("SELECT * FROM account_move_line WHERE move_id = %s ORDER BY id", (inv["move_id"],))
        entry = self.env["account.move"].with_context(**QUIET, check_move_validity=False).create({
            "move_type": "entry",
            "journal_id": self.etl.new_id("account_journal", inv["journal_id"]),
            "date": inv["move_date"] or inv["date_invoice"],
            "ref": f"{number} ({inv['type']} 6.1)",
            "line_ids": [Command.create({
                "account_id": self.etl.new_id("account_account", row["account_id"]),
                "partner_id": self.etl.new_id("res_partner", row["partner_id"]) or partner,
                "name": (row["name"] or "/").strip() or "/",
                "debit": float(row["debit"] or 0),
                "credit": float(row["credit"] or 0),
                "date_maturity": row["date_maturity"] or inv["move_date"],
            }) for row in rows],
        })
        entry.name = number
        entry.with_context(**QUIET).action_post()
        self.etl.bind("account_invoice", "account.move", [(inv["id"], entry.id)])
        self.etl.issue("invoice_as_entry", "account_invoice", inv["id"], number or "", f"importata come scrittura contabile: {error.splitlines()[0][:160]}")
        return entry

    def _align(self, move, inv):
        """Make the 19 entry equal to the 6.1 entry, account by account (rule 26: the ledger to the cent).

        6.1 documents carry manual tax corrections and entries edited after validation (opening «SALDO 2014 …»
        invoices whose entry differs from the document). The difference goes on the line of the same account:
        tax line first, then receivable/payable, then the product line; a missing account gets its own line.
        """
        target = self.ledger.get(inv["id"])
        if not target:
            return
        current = defaultdict(float)
        for line in move.line_ids:
            current[line.account_id.id] += line.balance
        diffs = {acc: round(target.get(acc, 0.0) - current.get(acc, 0.0), 2) for acc in set(target) | set(current)}
        diffs = {acc: d for acc, d in diffs.items() if abs(d) >= 0.005}
        if not diffs:
            return
        order = {"tax": 0, "payment_term": 1, "product": 2}
        commands = []
        for account, diff in diffs.items():
            lines = move.line_ids.filtered(lambda l, a=account: l.account_id.id == a).sorted(lambda l: order.get(l.display_type, 3))
            if lines:
                line = lines[0]
                balance = line.balance + diff
                commands.append(Command.update(line.id, {"balance": balance, "amount_currency": balance}))
            else:
                acc = self.env["account.account"].browse(account)
                is_term = acc.account_type in ("asset_receivable", "liability_payable")
                vals = {
                    "account_id": account, "balance": diff, "amount_currency": diff,
                    "name": "Allineamento alla scrittura 6.1", "partner_id": move.partner_id.commercial_partner_id.id,
                    # receivable/payable lines must be due-date lines in 19
                    "display_type": "payment_term" if is_term else "product",
                }
                if is_term:
                    vals["date_maturity"] = move.invoice_date_due or move.invoice_date or move.date
                commands.append(Command.create(vals))
        move.with_context(skip_invoice_sync=True, check_move_validity=False).write({"line_ids": commands})
        self.etl.issue(
            "ledger_aligned", "account_invoice", inv["id"], inv["number"] or "",
            "; ".join(f"{self.env['account.account'].browse(a).code} {d:+.2f}" for a, d in diffs.items()),
        )

    def _compare(self, chunk, by_old, terms):
        for inv in chunk:
            move = by_old.get(inv["id"])
            if not move:
                continue
            sign = -1 if float(inv["amount_total"] or 0) < 0 else 1  # negated quantities give a positive document
            checks = {
                "imponibile": (sign * float(inv["amount_untaxed"] or 0), move.amount_untaxed),
                "imposta": (sign * float(inv["amount_tax"] or 0), move.amount_tax),
                "totale": (sign * float(inv["amount_total"] or 0), move.amount_total),
            }
            term_total = abs(sum(float((r["debit"] or 0) - (r["credit"] or 0)) for r in terms.get(inv["id"], [])))
            if inv["state"] in ("open", "paid"):
                term_19 = abs(sum(move.line_ids.filtered(lambda l: l.display_type == "payment_term").mapped("balance")))
                checks["scadenze"] = (term_total, term_19)
            if inv["state"] in ("open", "paid"):
                ledger = self.ledger.get(inv["id"], {})
                by_account = defaultdict(float)
                for line in move.line_ids:
                    by_account[line.account_id.id] += line.balance
                off = sum(abs(round(ledger.get(a, 0.0) - by_account.get(a, 0.0), 2)) for a in set(ledger) | set(by_account))
                if off >= 0.01:
                    self.etl.issue("ledger_mismatch", "account_invoice", inv["id"], inv["number"] or "", f"scrittura diversa dalla 6.1 per {off:.2f} €")
            diffs = {k: round(b - a, 2) for k, (a, b) in checks.items() if abs(round(b - a, 2)) >= 0.01}
            if diffs:
                self.etl.issue(
                    "document_total_differs", "account_invoice", inv["id"], inv["number"] or "",
                    "; ".join(f"{k} 19−6.1 = {v:+.2f}" for k, v in diffs.items()),
                )
