"""Step «statements»: the 6.1 bank statements and cash registers as 19 bank statements, on the entries already migrated.

6.1 shape (measured on the 01/12/2026 dump): 924 account_bank_statement (921 confirmed, 3 draft of 2026) with
32.037 lines on 12 journals. A confirmed 6.1 line generated one journal entry: the step «moves» has already
migrated it, so here no entry is created and the balances per account and year do not move.

6.1 line → 6.1 entry
- ``account_bank_statement_line_move_rel`` is polluted (a line points to entries of other statements): a pair is
  kept only when the entry's lines carry the same ``statement_id`` as the line. That leaves 31.833 pairs, all 1:1;
- a confirmed line still without entry takes an unlinked posted entry of the same journal, same date and same
  amount on the bank account (one entry per line).
What is left has no entry in 6.1 (lines of the 3 draft statements, a few confirmed lines whose entry was deleted
or booked elsewhere): reported, not invented. The draft statements of 2026 are the bank work still to be
reconciled: step «statements_open» brings them in as 19 lines to reconcile (it moves the bank balance of 2026).

19 records
- account.bank.statement per 6.1 statement with at least one line: fo61 xmlid account_bank_statement_<id>, name,
  date, starting and ending balance of 6.1;
- account.bank.statement.line per 6.1 line, on the existing entry (``move_id``, ``account_move.statement_line_id``):
  fo61 xmlid account_bank_statement_line_<id>. Inserted in SQL because ``create`` would make a new entry; the
  computed fields (index, reconciled, residual, statement balances) are then computed by the ORM.
  A line is reconciled in 19 when its entry has no line on the suspense account: true for every 6.1 entry.

Journals: «Contante» (BNK1, cash account 2400150005) and «ASSEGNI» (ASG, cheques 2400100005) were bank journals in
6.1 because 6.1 cash registers worked differently; in 19 they become cash journals (cash register). The credit
cards stay bank journals: 19 «credit card» journals want a liability account, and 2400050030/31 are cash assets
charged to the current account.
"""

import logging
from collections import defaultdict

import psycopg2.extras

from .common import QUIET

_logger = logging.getLogger("fo_etl")

# 6.1 journal id → 19 journal type, where it changes
CASH_JOURNALS = {10: "cash", 26: "cash"}  # BNK1 Contante, ASG ASSEGNI
BANK_TYPES = ("bank", "cash", "credit")


class StatementStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env

    # ------------------------------------------------------------------ journals
    def journals(self):
        Journal = self.env["account.journal"].with_context(**QUIET)
        for old, jtype in CASH_JOURNALS.items():
            journal = Journal.browse(self.etl.new_id("account_journal", old))
            if not journal or journal.type == jtype:
                continue
            if journal.default_account_id.account_type != "asset_cash":
                self.etl.issue("journal_not_cash", "account_journal", old, journal.code, f"conto {journal.default_account_id.code} non di cassa: resta {journal.type}")
                continue
            journal.type = jtype
            _logger.info("journal %s %s → %s", journal.code, journal.name, jtype)

    # ------------------------------------------------------------- 6.1 links
    def links(self):
        """{6.1 statement line id: 6.1 move id}."""
        result = {r["statement_line_id"]: r["move_id"] for r in self.etl.rows(
            """SELECT r.statement_line_id, r.move_id
               FROM account_bank_statement_line_move_rel r
               JOIN account_bank_statement_line l ON l.id = r.statement_line_id
               WHERE EXISTS (SELECT 1 FROM account_move_line x WHERE x.move_id = r.move_id AND x.statement_id = l.statement_id)"""
        )}
        # confirmed lines without entry: an unlinked entry of the same journal, date and bank amount
        used = set(result.values())
        candidates = self.etl.rows(
            """SELECT l.id AS line_id, m.id AS move_id
               FROM account_bank_statement_line l
               JOIN account_bank_statement s ON s.id = l.statement_id AND s.state = 'confirm'
               JOIN account_journal j ON j.id = s.journal_id
               JOIN account_move m ON m.journal_id = s.journal_id AND m.date = l.date AND m.state = 'posted'
               WHERE NOT (l.id = ANY(%s))
                 AND NOT EXISTS (SELECT 1 FROM account_invoice i WHERE i.move_id = m.id)
                 AND round(l.amount, 2) = (SELECT round(sum(x.debit - x.credit), 2) FROM account_move_line x
                                           WHERE x.move_id = m.id AND x.account_id = j.default_debit_account_id)
               ORDER BY l.id, m.id""",
            (list(result),),
        )
        matched = 0
        for row in candidates:
            if row["line_id"] in result or row["move_id"] in used:
                continue
            result[row["line_id"]] = row["move_id"]
            used.add(row["move_id"])
            matched += 1
        _logger.info("statements: %s lines linked to their 6.1 entry, %s of them by journal/date/amount", len(result), matched)
        return result

    # ---------------------------------------------------------------------- run
    def run(self):
        self.journals()
        links = self.links()
        statements = self.etl.rows("SELECT * FROM account_bank_statement ORDER BY journal_id, date, id")
        lines = defaultdict(list)
        for row in self.etl.rows("SELECT * FROM account_bank_statement_line ORDER BY statement_id, sequence, id"):
            lines[row["statement_id"]].append(row)
        moves = self.etl.id_map("account_move")
        done_lines = self.etl.id_map("account_bank_statement_line")
        self.env.cr.execute("SELECT id FROM account_move WHERE statement_line_id IS NOT NULL")
        taken = {r[0] for r in self.env.cr.fetchall()}
        Journal = self.env["account.journal"]

        todo = []  # (statement 6.1, journal 19, [(line 6.1, move 19)])
        for st in statements:
            journal = Journal.browse(self.etl.new_id("account_journal", st["journal_id"]))
            if journal.type not in BANK_TYPES:
                self.etl.issue("statement_journal_not_bank", "account_bank_statement", st["id"], st["name"],
                               f"registro {journal.code} è {journal.type} in 19: {len(lines[st['id']])} righe non portate")
                continue
            pairs = []
            for line in lines[st["id"]]:
                if line["id"] in done_lines:
                    continue
                move61 = links.get(line["id"])
                if not move61:
                    if st["state"] == "confirm":
                        self.etl.issue("statement_line_no_move", "account_bank_statement_line", line["id"], st["name"],
                                       f"{line['date']} {float(line['amount'] or 0):.2f} «{line['name']}»: confermata senza scrittura in 6.1")
                    else:
                        # the bank work in progress at the stop: it enters only with the cut-over step «statements_open»
                        self.etl.issue("statement_draft_line", "account_bank_statement_line", line["id"], st["name"],
                                       f"{line['date']} {float(line['amount'] or 0):.2f} «{line['name']}»: estratto in bozza, "
                                       "da portare con lo step statements_open dopo verify")
                    continue
                move19 = moves.get(move61)
                if not move19:
                    self.etl.issue("statement_line_move_missing", "account_bank_statement_line", line["id"], st["name"], f"scrittura 6.1 {move61} non migrata")
                    continue
                if move19 in taken:
                    self.etl.issue("statement_line_move_taken", "account_bank_statement_line", line["id"], st["name"], f"scrittura 19 {move19} già su un'altra riga")
                    continue
                taken.add(move19)
                pairs.append((line, move19))
            if pairs or self.etl.new_id("account_bank_statement", st["id"]):
                todo.append((st, journal, pairs))
            elif st["state"] == "confirm":
                self.etl.issue("statement_empty", "account_bank_statement", st["id"], st["name"], "nessuna riga con scrittura: estratto non portato")

        self.statements(todo)
        new_lines = self.lines(todo)
        self.recompute(new_lines, todo)
        self.check_liquidity(new_lines)

    def statements(self, todo):
        items = [(st["id"], {
            "name": st["name"],
            "journal_id": journal.id,
            "date": st["date"],
            "balance_start": float(st["balance_start"] or 0),
            "balance_end_real": float(st["balance_end_real"] or 0),
        }) for st, journal, pairs in todo if pairs]
        self.etl.create_batch("account_bank_statement", "account.bank.statement", items, context=QUIET)

    def lines(self, todo):
        users = self.etl.id_map("res_users")
        admin = users.get(1) or self.env.ref("base.user_admin").id
        company = self.env.company
        values = []
        for st, journal, pairs in todo:
            statement = self.etl.new_id("account_bank_statement", st["id"])
            for line, move19 in pairs:
                values.append((
                    line["id"], move19, journal.id, company.id, statement, line["sequence"] or 1,
                    self.etl.new_id("res_partner", line["partner_id"]) or None,
                    (line["name"] or "").strip() or "/", float(line["amount"] or 0), company.currency_id.id,
                    journal.reconcile_mode if "reconcile_mode" in journal._fields else None,
                    line["create_date"], users.get(line["create_uid"], admin),
                    line["write_date"] or line["create_date"], users.get(line["write_uid"] or line["create_uid"], admin),
                ))
        if not values:
            return self.env["account.bank.statement.line"]
        self.env.flush_all()
        # why: account.bank.statement.line.create always makes a new journal entry; the entry exists already
        created = psycopg2.extras.execute_values(
            self.env.cr._obj,
            """INSERT INTO account_bank_statement_line
                   (move_id, journal_id, company_id, statement_id, sequence, partner_id, payment_ref, amount, currency_id,
                    amount_currency, reconcile_mode, create_date, create_uid, write_date, write_uid)
               SELECT v.move_id, v.journal_id, v.company_id, v.statement_id, v.sequence, v.partner_id, v.payment_ref, v.amount,
                      v.currency_id, 0, v.reconcile_mode, v.cd, v.cu, v.wd, v.wu
               FROM (VALUES %s) AS v(old, move_id, journal_id, company_id, statement_id, sequence, partner_id, payment_ref,
                                     amount, currency_id, reconcile_mode, cd, cu, wd, wu)
               ORDER BY v.old
               RETURNING id, move_id""",
            values,
            template="(%s, %s, %s, %s, %s, %s, %s, %s, %s::numeric, %s, %s, %s::timestamp, %s, %s::timestamp, %s)",
            fetch=True,
            page_size=len(values),
        )
        by_move = dict((move, line_id) for line_id, move in created)
        pairs = [(v[0], by_move[v[1]]) for v in values]
        self.env.cr.execute(
            """UPDATE account_move m SET statement_line_id = l.id FROM account_bank_statement_line l
               WHERE l.id = ANY(%s) AND m.id = l.move_id""",
            ([line_id for _old, line_id in pairs],),
        )
        self.etl.bind("account_bank_statement_line", "account.bank.statement.line", pairs)
        self.env.invalidate_all()
        _logger.info("account_bank_statement_line → account.bank.statement.line: %s created on existing entries", len(pairs))
        return self.env["account.bank.statement.line"].browse([line_id for _old, line_id in pairs])

    def recompute(self, lines, todo):
        """Computed fields of the inserted lines and of their statements, through the ORM."""
        Line = self.env["account.bank.statement.line"]
        for fname in ("currency_id", "amount_currency", "internal_index", "is_reconciled", "amount_residual"):
            self.env.add_to_compute(Line._fields[fname], lines)
        self.env.flush_all()
        statements = lines.statement_id
        Statement = self.env["account.bank.statement"]
        # in two passes: is_complete compares amounts in the statement currency
        for group in (("journal_id", "company_id", "currency_id"), ("first_line_index", "balance_end", "is_complete")):
            for fname in group:
                self.env.add_to_compute(Statement._fields[fname], statements)
            self.env.flush_all()
        # the 6.1 statement date (19 would take the date of the last line)
        dates = {self.etl.new_id("account_bank_statement", st["id"]): st["date"] for st, _journal, pairs in todo if pairs}
        for statement in statements:
            if dates.get(statement.id) and statement.date != dates[statement.id]:
                statement.with_context(**QUIET).date = dates[statement.id]
        self.env.flush_all()

    def check_liquidity(self, lines):
        """Lines whose entry does not move the bank account by the line amount (6.1 user errors): reported."""
        for line in lines:
            liquidity = line.move_id.line_ids.filtered(lambda l: l.account_id == line.journal_id.default_account_id)
            if len(liquidity) != 1 or line.currency_id.compare_amounts(sum(liquidity.mapped("balance")), line.amount):
                self.etl.issue("statement_line_liquidity", "account_bank_statement_line", line.id, line.move_id.name,
                               f"riga {line.amount:.2f}, conto banca {sum(liquidity.mapped('balance')):.2f} su {len(liquidity)} righe")


class OpenStatementStep:
    """Step «statements_open»: the lines of the 6.1 draft statements, still to be reconciled, as 19 lines to reconcile.

    In 6.1 they have no journal entry. In 19 every statement line has one: bank account against the suspense account
    of the journal, until someone reconciles it. So this step moves the bank and suspense balances of their year
    (2026 on the 01/12 dump), and the step «verify» shows it: run it only if the 2026 work goes on in 19.
    """

    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env

    def run(self):
        statements = self.etl.rows("SELECT * FROM account_bank_statement WHERE state = 'draft' ORDER BY date, id")
        Statement = self.env["account.bank.statement"].with_context(**QUIET)
        Line = self.env["account.bank.statement.line"].with_context(**QUIET)
        for st in statements:
            journal = self.env["account.journal"].browse(self.etl.new_id("account_journal", st["journal_id"]))
            if journal.type not in BANK_TYPES:
                continue
            rows = self.etl.rows("SELECT * FROM account_bank_statement_line WHERE statement_id = %s ORDER BY sequence, id", (st["id"],))
            done = self.etl.id_map("account_bank_statement_line")
            rows = [r for r in rows if r["id"] not in done]
            if not rows:
                continue
            statement = Statement.browse(self.etl.new_id("account_bank_statement", st["id"]))
            created = self.etl.create_batch("account_bank_statement_line", "account.bank.statement.line", [(r["id"], {
                "journal_id": journal.id,
                "date": r["date"],
                "sequence": r["sequence"] or 1,
                "payment_ref": (r["name"] or "").strip() or "/",
                "partner_id": self.etl.new_id("res_partner", r["partner_id"]),
                "amount": float(r["amount"] or 0),
            }) for r in rows], context=QUIET)
            if not statement:
                statement = self.etl.create_batch("account_bank_statement", "account.bank.statement", [(st["id"], {
                    "name": st["name"],
                    "journal_id": journal.id,
                    "line_ids": [(6, 0, created.ids)],
                    "balance_start": float(st["balance_start"] or 0),
                    "balance_end_real": float(st["balance_end_real"] or 0),
                })], context=QUIET)
            else:
                created.statement_id = statement
            _logger.info("statements_open %s: %s lines to reconcile", st["name"], len(created))
