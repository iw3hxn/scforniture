"""Step «closings»: the 6.1 year-end closings and reopenings, as entries in their own journals and as OCA closings.

6.1 shape (measured on the 01/12/2026 dump): 11 closings (account_fiscal_year_closing_fyc, years 2014-2024, all
created 23-25/11/2025, state «in_progress», fiscal years still open), each with four posted entries:
- C-EC (journal «Chiusura Conto Economico»): every P&L account to 9900050005 PROFITTI E PERDITE, on 31/12;
- UT-PE (journal «Utile / Perdita»): 9900050005 to 2800450005 UTILE DI ESERCIZIO, on 31/12;
- CHIU (journal «Chiusure contabili»): every balance sheet account to zero, on 31/12;
- OPEJ (journal «Giornale delle voci di apertura»): the reopening of 1 January, the mirror of CHIU.
2025 is not closed in 6.1: its opening OPEJ-2025-0002 is the last one.

19 records
- the 44 entries, line by line like the «moves» step (same journals, dates, numbers; the partner of a partner
  sub-account line comes from the sub-account), fo61 xmlid account_move_<id>;
- one account.fiscalyear.closing (OCA account_fiscal_year_closing) per 6.1 closing, state «posted», with its four
  move configurations pointing to the entries, which carry fyc_id and closing_type: fo61 xmlid
  account_fiscal_year_closing_fyc_<id>;
- the CHIU line and the OPEJ line of the same reconcilable account and partner are reconciled together: they
  net to zero and must not stay as open items (6.1 has partner sub-accounts and no open-item list on them);
- the closing template «Chiusura esercizio (come 6.1)» (fo61 xmlid fyc_template_fo), the same four entries for
  the years closed from 19 (2025 onwards): Accounting > Configuration > Fiscal year closing templates.

The «moves» step still skips these entries (MoveStep._excluded): they belong to this step.
"""

import logging
from collections import defaultdict

from odoo import Command

from .common import QUIET
from .moves import MoveStep

_logger = logging.getLogger("fo_etl")

PL_TYPES = ("income", "income_other", "expense", "expense_depreciation", "expense_direct_cost")
PL_SUMMARY = "9900050005"  # PROFITTI E PERDITE: destination of C-EC, source of UT-PE
RESULT = "2800450005"  # UTILE DI ESERCIZIO: destination of UT-PE (equity_unaffected in 19)
TEMPLATE_XMLID = "fyc_template_fo"


class ClosingStep(MoveStep):
    def run(self):
        self._moves()
        self._closings()
        self._reconcile_pairs()
        self.template()

    # ---------------------------------------------------------------- moves
    def _moves(self):
        excluded = self._excluded()
        done = self.etl.id_map("account_move")
        moves = [m for m in self.etl.rows(
            """SELECT m.*, j.code AS journal_code FROM account_move m JOIN account_journal j ON j.id = m.journal_id
               WHERE m.id = ANY(%s) ORDER BY m.date, m.id""", (list(excluded),)) if m["id"] not in done]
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
        for line in (x for rows in lines.values() for x in rows):
            if not self.etl.new_id("account_account", line["account_id"]):
                self.etl.issue("closing_account_missing", "account_move_line", line["id"], line["name"], f"conto 6.1 {line['account_id']} non migrato")
        self._create(moves, lines, sub_partner)
        _logger.info("closings: %s entries", len(moves))

    # ------------------------------------------------------------- closings
    def _closings(self):
        Move = self.env["account.move"]
        items = []
        for f in self.etl.rows(
            """SELECT f.*, fy.date_start, fy.date_stop FROM account_fiscal_year_closing_fyc f
               JOIN account_fiscalyear fy ON fy.id = f.closing_fiscalyear_id ORDER BY fy.date_start"""
        ):
            configs = []
            for seq, code, desc, move_type, journal, date, move, inverse in (
                (1, "C-EC", f["lp_description"], "loss_profit", f["lp_journal_id"], f["lp_date"], f["loss_and_profit_move_id"], False),
                (2, "UT-PE", f["nlp_description"], "loss_profit", f["nlp_journal_id"], f["nlp_date"], f["net_loss_and_profit_move_id"], False),
                (3, "CHIU", f["c_description"], "closing", f["c_journal_id"], f["c_date"], f["closing_move_id"], False),
                (4, "OPEJ", f["o_description"], "opening", f["o_journal_id"], f["o_date"], f["opening_move_id"], "CHIU"),
            ):
                new_move = self.etl.new_id("account_move", move)
                if move and not new_move:
                    self.etl.issue("closing_move_missing", "account_fiscal_year_closing_fyc", f["id"], f["name"], f"scrittura 6.1 {move} ({code}) non migrata")
                configs.append(Command.create({
                    "sequence": seq, "code": code, "name": desc or code, "move_type": move_type, "inverse": inverse,
                    "journal_id": self.etl.new_id("account_journal", journal), "date": date, "move_id": new_move,
                    "closing_type_default": "balance", "enabled": True,
                }))
            items.append((f["id"], {
                "name": f["name"],
                "year": f["date_stop"].year,
                "date_start": f["date_start"],
                "date_end": f["date_stop"],
                "date_opening": f["o_date"],
                "check_draft_moves": bool(f["check_draft_moves"]),
                "company_id": self.env.company.id,
                "state": "posted",
                "calculation_date": f["write_date"],
                "move_config_ids": configs,
            }))
        records = self.etl.create_batch("account_fiscal_year_closing_fyc", "account.fiscalyear.closing", items, context=QUIET)
        for closing in records:
            for config in closing.move_config_ids.filtered("move_id"):
                # why: posted entries; fyc_id/closing_type are not hashed fields, the ORM write is allowed
                Move.browse(config.move_id.id).with_context(**QUIET).write({"fyc_id": closing.id, "closing_type": config.move_type})

    # ------------------------------------------------- CHIU ↔ OPEJ reconcile
    def _reconcile_pairs(self):
        Line = self.env["account.move.line"].with_context(**QUIET)
        closings = self.env["account.fiscalyear.closing"].browse(list(self.etl.id_map("account_fiscal_year_closing_fyc").values()))
        reconciled = 0
        for closing in closings:
            close = closing.move_config_ids.filtered(lambda c: c.code == "CHIU").move_id
            opening = closing.move_config_ids.filtered(lambda c: c.code == "OPEJ").move_id
            if not close or not opening:
                continue
            groups = defaultdict(lambda: Line.browse())
            for line in (close | opening).line_ids:
                if line.account_id.reconcile and not line.reconciled:
                    groups[(line.account_id, line.partner_id)] |= line
            plan = []
            for (account, partner), part in groups.items():
                if len(part.move_id) < 2:
                    continue
                if abs(round(sum(part.mapped("balance")), 2)) >= 0.01:
                    self.etl.issue("closing_pair_unbalanced", "account_fiscal_year_closing_fyc", closing.year, account.code,
                                   f"{partner.name or '-'}: chiusura e riapertura non si annullano ({sum(part.mapped('balance')):+.2f})")
                    continue
                plan.append(part)
            try:
                # why: one plan per year; reconcile() per pair re-syncs the 300-line entries every time (20+ minutes)
                with self.env.cr.savepoint():
                    Line._reconcile_plan(plan)
                reconciled += len(plan)
            except Exception as error:  # isolate the year, report it, go on
                self.etl.issue("closing_pair_failed", "account_fiscal_year_closing_fyc", closing.year, "", str(error).splitlines()[0][:160])
            _logger.info("closings %s: %s closing/opening pairs reconciled", closing.year, len(plan))
        _logger.info("closings: %s closing/opening pairs reconciled", reconciled)

    # ------------------------------------------------------------- template
    def pl_patterns(self):
        """Code patterns (=ilike) that cover every P&L account and no other: shortest prefixes of one kind only."""
        accounts = self.env["account.account"].with_context(active_test=False).search([("company_ids", "in", self.env.company.ids)])
        kind = {a.code: ("summary" if a.code == PL_SUMMARY else "pl" if a.account_type in PL_TYPES else "bs") for a in accounts}
        patterns = []

        def walk(prefix):
            codes = [c for c in kind if c.startswith(prefix)]
            kinds = {kind[c] for c in codes}
            if kinds == {"pl"}:
                patterns.append(prefix if prefix in kind and len(codes) == 1 else prefix + "%")
                return
            if "pl" not in kinds:
                return
            if prefix in kind and kind[prefix] == "pl":
                patterns.append(prefix)
            for char in sorted({c[len(prefix)] for c in codes if len(c) > len(prefix)}):
                walk(prefix + char)

        walk("")
        return patterns

    def template(self):
        """The closing template that reproduces the 6.1 closing; journals per company (company_dependent)."""
        template = self.env.ref(f"fo61.{TEMPLATE_XMLID}", raise_if_not_found=False)
        journals = {code: self.env["account.journal"].search([("code", "=", code), ("company_id", "=", self.env.company.id)], limit=1)
                    for code in ("C-EC", "UT-PE", "CHIU", "OPEJ")}
        configs = [
            ("C-EC", "Perdite e profitti", "loss_profit", "last_ending", False,
             [(pattern, PL_SUMMARY) for pattern in self.pl_patterns()], []),
            ("UT-PE", "Perdite e profitti netti", "loss_profit", "last_ending", False, [(PL_SUMMARY, RESULT)], []),
            # every account: P&L ones are already at zero after C-EC and UT-PE, so only balance sheet ones get a line
            ("CHIU", "Chiusura anno fiscale", "closing", "last_ending", False, [("%", False)],
             [("asset_receivable", "unreconciled"), ("liability_payable", "unreconciled")]),
            ("OPEJ", "Apertura anno fiscale", "opening", "first_opening", "CHIU", [], []),
        ]
        values = {
            "name": "Chiusura esercizio (come 6.1)",
            "chart_template": self.env.company.chart_template,
            "check_draft_moves": True,
            "company_id": self.env.company.id,
            "move_config_ids": [Command.clear()] + [Command.create({
                "sequence": seq, "code": code, "name": name, "move_type": move_type, "move_date": move_date,
                "inverse": inverse, "closing_type_default": "balance",
                "mapping_ids": [Command.create({"name": False, "src_accounts": src, "dest_account": dest}) for src, dest in mappings],
                "closing_type_ids": [Command.create({"account_type": t, "closing_type": c}) for t, c in types],
            }) for seq, (code, name, move_type, move_date, inverse, mappings, types) in enumerate(configs, 1)],
        }
        Template = self.env["account.fiscalyear.closing.template"].with_context(**QUIET)
        if template:
            template.write(values)
        else:
            template = Template.create(values)
            self.env["ir.model.data"].create({"module": "fo61", "name": TEMPLATE_XMLID, "model": template._name, "res_id": template.id, "noupdate": True})
        for config in template.move_config_ids:
            config.with_company(self.env.company).journal_id = journals[config.code]
        _logger.info("closings: template «%s», C-EC on %s patterns", template.name, len(configs[0][5]))
        return template
