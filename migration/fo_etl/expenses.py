"""Step «expenses»: 6.1 employees and expense notes → hr.employee and hr.expense (moduli_61_19.md A4).

6.1 (hr_expense + hr_expense_extended): 23 employees, 342 notes (hr_expense_expense: 340 «accepted», 2
«confirm», none «done») with 1.462 lines (hr_expense_line), all paid by the employee, no analytic account, no
task, no link to an accounting entry. The accounting was written by hand in «PRIMA NOTA - GENERICO»: one entry
per note, credit on 1800350026 «DEBITI PER ANTICIPI DI TERZI», reference = the note reference (GIO/31/10/2024…).
Those entries are already in 19 (step «moves»): here they are linked, never written again.

- Employees: one hr.employee per 6.1 employee. «XXXDIMESSO …» / «XXXLICENZIATO …» in the name meant «left»:
  the name is cleaned and the employee archived. The 6.1 user is linked only where it belongs to one employee
  (6.1 user 7 sits on 7 employees, 19 allows one employee per user and company). 6.1 employee 1 «Administrator»
  is the 19 admin employee; 6.1 34 «Incipini Valerio» is a second record of 33 (same user, no notes): merged.
- Expenses: 19 has no expense sheet, one hr.expense per 6.1 line, named as the line; the 6.1 note is written in
  «Internal Notes». No taxes (6.1 had none), total = quantity × unit amount. The seven 6.1 expense products
  become «Can be expensed» with cost 0 (with cost 1 as in 6.1, 19 would compute every new expense as qty × 1 €).
- Link to the entry: by reference (employee initials + month/year of the note), else by amount and date (±45 days)
  on the 1800350026 entries not used yet. A linked expense shows «Posted» with its entry; the others keep their
  6.1 approval state (accepted → approved, confirm → submitted) and are listed as issues: in 19 an approved expense
  can still be posted, which would account it a second time, so they must be checked by accounting.
"""

import logging
import re
from collections import defaultdict
from decimal import Decimal

from .common import QUIET

_logger = logging.getLogger("fo_etl")

DEBT_ACCOUNT = "1800350026"  # 6.1 «DEBITI PER ANTICIPI DI TERZI»: what the company owes the employee
DATE_WINDOW = 45  # days between note date and entry date for a match on the amount
LEFT_MARKERS = re.compile(r"X{3}\s*(DIMESSO|LICENZIATO)\s*-?|(DIMESSO|LICENZIATO)\s*X{3}|-\s*$|^\s*-", re.IGNORECASE)
MERGED_EMPLOYEES = {34: 33}  # 6.1 duplicate employee → 6.1 employee kept
HR_MANAGER_61 = 16  # 6.1 res_groups «Human Resources / Manager»
APPROVAL = {"accepted": "approved", "confirm": "submitted", "draft": False}


def _ref_key(ref):
    """(initials, month, year % 100) of a note or entry reference: GIO/31.10.2024, CAN/FA157FE/03/2022 …"""
    ref = (ref or "").upper()
    initials = re.match(r"\s*([A-Z]{3})", ref)
    date = re.search(r"(\d{1,2})\D+(\d{1,2})\D+(\d{2,4})", ref) or re.search(r"()(\d{1,2})\D+(\d{4})", ref)
    if not initials or not date:
        return None
    return initials.group(1), int(date.group(2)), int(date.group(3)) % 100


def _clean_name(name):
    cleaned = LEFT_MARKERS.sub(" ", name)
    cleaned = LEFT_MARKERS.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip(" -")


class ExpensesStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.report = []

    def run(self):
        self.employees()
        self.products()
        self.expense_managers()
        self.expenses()
        for line in self.report:
            _logger.info("expenses: %s", line)

    # ------------------------------------------------------------ employees
    def employees(self):
        rows = self.etl.rows(
            """SELECT e.id, r.name, r.active, r.user_id, e.work_email, e.work_phone, e.mobile_phone
               FROM hr_employee e JOIN resource_resource r ON r.id = e.resource_id ORDER BY e.id"""
        )
        users_count = defaultdict(int)
        for row in rows:
            if row["id"] not in MERGED_EMPLOYEES and row["user_id"]:
                users_count[row["user_id"]] += 1
        done = self.etl.id_map("hr_employee")
        Employee = self.env["hr.employee"].with_context(active_test=False)
        admin_employee = Employee.search([("user_id", "=", self.env.ref("base.user_admin").id)], limit=1)
        if 1 not in done and admin_employee:
            self.etl.bind("hr_employee", "hr.employee", [(1, admin_employee.id)])
        items = []
        for row in rows:
            if row["id"] == 1 or row["id"] in MERGED_EMPLOYEES:
                continue
            name = _clean_name(row["name"])
            left = name != row["name"].strip()
            user = False
            if row["user_id"] and users_count[row["user_id"]] == 1:
                user = self.etl.new_id("res_users", row["user_id"])
            elif row["user_id"]:
                self.etl.issue("employee_shared_user", "hr_employee", row["id"], name,
                               f"utente 6.1 {row['user_id']} su {users_count[row['user_id']]} dipendenti: collegato in 19 solo se un utente ha lo stesso nome")
            if left:
                self.etl.issue("employee_left", "hr_employee", row["id"], name, f"«{row['name'].strip()}» in 6.1: archiviato")
            items.append((row["id"], {
                "name": name,
                "active": bool(row["active"]) and not left,
                "user_id": user,
                # why: the 6.1 work e-mail of the employees who left is the company mailbox, not theirs
                "work_email": False if (row["work_email"] or "").startswith("info@") else (row["work_email"] or False),
                "work_phone": row["work_phone"] or False,
                "mobile_phone": row["mobile_phone"] or False,
            }))
        todo = [(old, vals) for old, vals in items if old not in done]
        if todo:
            # why: not create_batch: Etl.stamp follows _inherits, and hr.employee → hr.version goes through a
            # non-stored version_id; the 6.1 dates go on the employee row only
            records = Employee.with_context(**QUIET).create([vals for _old, vals in todo])
            pairs = [(old, rec.id) for (old, _vals), rec in zip(todo, records)]
            self.etl.bind("hr_employee", "hr.employee", pairs)
            self._stamp_employees(pairs)
        for old, kept in MERGED_EMPLOYEES.items():
            if old not in self.etl.id_map("hr_employee") and self.etl.new_id("hr_employee", kept):
                self.etl.bind("hr_employee", "hr.employee", [(old, self.etl.new_id("hr_employee", kept))])
                self.etl.issue("employee_merged", "hr_employee", old, "", f"doppione del dipendente 6.1 {kept}: unito")
        linked = self._link_users_by_name()
        self.report.append(f"dipendenti: 6.1 {len(rows)}, 19 collegati {len(self.etl.id_map('hr_employee'))}, utente trovato per nome ora {linked}")

    def _link_users_by_name(self):
        """Employees without a user get the internal user with the same name (6.1 user 7 was on 8 employees).

        Same words in any order («SCREPANTI GILBERTO» = «Gilberto Screpanti»), active users first; a name matching
        two users, or a user already on an employee, is left alone.
        """
        def words(name):
            return frozenset((name or "").upper().split())

        Employee = self.env["hr.employee"].with_context(active_test=False)
        employees = Employee.browse(list(self.etl.id_map("hr_employee").values())).filtered(lambda e: not e.user_id)
        taken = set(Employee.search([("user_id", "!=", False)]).user_id.ids)
        users = self.env["res.users"].with_context(active_test=False).search([("share", "=", False)], order="active desc, id")
        by_name = defaultdict(list)
        for user in users:
            by_name[words(user.name)].append(user)
        linked = 0
        for employee in employees:
            candidates = by_name.get(words(employee.name), [])
            active = [u for u in candidates if u.active] or candidates
            if len(active) == 1 and active[0].id not in taken:
                employee.user_id = active[0]
                taken.add(active[0].id)
                linked += 1
            elif len(active) > 1:
                self.etl.issue("employee_user_ambiguous", "hr_employee", 0, employee.name, f"{len(active)} utenti con lo stesso nome: non collegato")
        return linked

    def _stamp_employees(self, pairs):
        self.env.flush_all()
        users = self.etl.id_map("res_users")
        admin = users.get(1) or self.env.ref("base.user_admin").id
        new_ids = dict(pairs)
        for row in self.etl.rows("SELECT id, create_date, create_uid, write_date, write_uid FROM hr_employee WHERE id = ANY(%s)", (list(new_ids),)):
            if row["create_date"]:
                self.env.cr.execute(
                    "UPDATE hr_employee SET create_date = %s, create_uid = %s, write_date = %s, write_uid = %s WHERE id = %s",
                    (row["create_date"], users.get(row["create_uid"], admin), row["write_date"] or row["create_date"],
                     users.get(row["write_uid"] or row["create_uid"], admin), new_ids[row["id"]]),
                )
        self.env.invalidate_all()

    def expense_managers(self):
        """6.1 «Human Resources / Manager» validated the expense notes (imattetti, egranatelli): Expenses › Administrator."""
        logins = [r["login"] for r in self.etl.rows(
            """SELECT u.login FROM res_users u JOIN res_groups_users_rel r ON r.uid = u.id
               WHERE r.gid = %s AND u.active AND u.id <> 1""", (HR_MANAGER_61,))]
        group = self.env.ref("hr_expense.group_hr_expense_manager")
        users = self.env["res.users"].search([("login", "in", logins)])
        missing = users.filtered(lambda u: group not in u.group_ids)
        if missing:
            group.user_ids = [(4, user.id) for user in missing]
        self.report.append(f"gestori note spese (HR Manager 6.1 {len(logins)}): {', '.join(users.mapped('login'))}, aggiunti ora {len(missing)}")

    # ------------------------------------------------------------- products
    def products(self):
        product_ids = [r["product_id"] for r in self.etl.rows("SELECT DISTINCT product_id FROM hr_expense_line WHERE product_id IS NOT NULL")]
        products = self.env["product.product"].browse([self.etl.new_id("product_variant", p) for p in product_ids if self.etl.new_id("product_variant", p)])
        todo = products.filtered(lambda p: not p.can_be_expensed or p.standard_price)
        todo.product_tmpl_id.can_be_expensed = True
        todo.standard_price = 0.0
        self.report.append(f"prodotti nota spese: {len(products)} di {len(product_ids)}, sistemati ora {len(todo)}")

    # ------------------------------------------------------------- expenses
    def _match_entries(self, notes):
        """{6.1 note id: (6.1 move id, how)} on the hand-written 1800350026 entries."""
        entries = self.etl.rows(
            """SELECT m.id, m.date, m.ref, sum(l.credit) AS credit
               FROM account_move m JOIN account_move_line l ON l.move_id = m.id
               JOIN account_account a ON a.id = l.account_id
               WHERE a.code = %s AND l.credit > 0 AND m.ref NOT ILIKE 'apertura%%'
               GROUP BY m.id, m.date, m.ref""",
            (DEBT_ACCOUNT,),
        )
        by_key = defaultdict(list)
        for entry in entries:
            key = _ref_key(entry["ref"])
            if key:
                by_key[key].append(entry)
        used, matches = set(), {}
        for note in sorted(notes, key=lambda n: (n["date"], n["id"])):
            free = [e for e in by_key.get(_ref_key(note["ref"]), []) if e["id"] not in used]
            exact = [e for e in free if e["credit"] == note["total"]]
            hit, how = None, None
            if len(exact) == 1:
                hit, how = exact[0], "riferimento e importo"
            elif len(free) == 1:
                hit, how = free[0], f"riferimento, importo diverso ({free[0]['credit']} contro {note['total']})"
            else:
                same = [e for e in entries if e["id"] not in used and e["credit"] == note["total"]
                        and abs((e["date"] - note["date"]).days) <= DATE_WINDOW]
                if len(same) == 1:
                    hit, how = same[0], "importo e data"
            if hit:
                used.add(hit["id"])
                matches[note["id"]] = (hit["id"], how, hit["ref"])
        return matches, len(entries)

    def expenses(self):
        notes = self.etl.rows(
            """SELECT e.id, e.name, e.ref, e.date, e.date_valid, e.state, e.employee_id,
                      round(sum(l.unit_amount * l.unit_quantity)::numeric, 2) AS total
               FROM hr_expense_expense e JOIN hr_expense_line l ON l.expense_id = e.id
               GROUP BY e.id ORDER BY e.id"""
        )
        matches, entry_count = self._match_entries(notes)
        lines = self.etl.rows("SELECT * FROM hr_expense_line ORDER BY expense_id, sequence, id")
        by_note = {n["id"]: n for n in notes}
        Move = self.env["account.move"]
        items, linked_notes, skipped = [], set(), 0
        for line in lines:
            note = by_note[line["expense_id"]]
            employee = self.etl.new_id("hr_employee", note["employee_id"])
            if not employee:
                self.etl.issue("expense_no_employee", "hr_expense_line", line["id"], line["name"], f"dipendente 6.1 {note['employee_id']} non migrato: saltata")
                skipped += 1
                continue
            move = False
            if note["id"] in matches:
                move = Move.browse(self.etl.new_id("account_move", matches[note["id"]][0])).exists()
                if not move:
                    self.etl.issue("expense_entry_missing", "hr_expense_expense", note["id"], note["name"],
                                   f"scrittura 6.1 {matches[note['id']][0]} non migrata")
            amount = Decimal(str(line["unit_amount"] or 0)) * Decimal(str(line["unit_quantity"] or 1))
            vals = {
                "name": line["name"].strip(),
                "date": line["date_value"],
                "employee_id": employee,
                "product_id": self.etl.new_id("product_variant", line["product_id"]) or False,
                "quantity": line["unit_quantity"] or 1.0,
                "price_unit": float(line["unit_amount"] or 0),
                "total_amount_currency": float(round(amount, 2)),
                "tax_ids": [(6, 0, [])],
                "payment_mode": "own_account",
                "description": "\n".join(filter(None, [
                    f"Nota spese OpenERP 6.1: {note['name']} ({note['ref'] or 'senza riferimento'})",
                    line["ref"] and f"Riferimento riga: {line['ref']}",
                    line["description"],
                ])),
                "approval_state": APPROVAL.get(note["state"], False),
                "approval_date": note["date_valid"] if note["state"] == "accepted" else False,
                "account_move_id": move.id if move else False,
            }
            if move:
                linked_notes.add(note["id"])
            items.append((line["id"], vals))
        records = self.etl.create_batch("hr_expense_line", "hr.expense", items, context=QUIET)
        for note in notes:
            if note["id"] in matches and note["id"] in linked_notes:
                how = matches[note["id"]][1]
                if how != "riferimento e importo":
                    self.etl.issue("expense_linked_by_" + ("amount" if how == "importo e data" else "ref_amount_differs"),
                                   "hr_expense_expense", note["id"], note["name"], f"collegata a «{matches[note['id']][2]}» per {how}")
            elif note["id"] not in linked_notes:
                self.etl.issue("expense_without_entry", "hr_expense_expense", note["id"], note["name"],
                               f"nessuna scrittura 1800350026 per {note['ref'] or '-'} del {note['date']:%d/%m/%Y}, {note['total']} €: "
                               "resta approvata senza registrazione, da non contabilizzare di nuovo senza controllo")
        total19 = sum(self.env["hr.expense"].search([("id", "in", list(self.etl.id_map("hr_expense_line").values()))]).mapped("total_amount"))
        self.report.append(
            f"note spese 6.1 {len(notes)} ({len(lines)} righe, {sum(n['total'] for n in notes)} €), create ora {len(records)}, saltate {skipped}; "
            f"in 19 {len(self.etl.id_map('hr_expense_line'))} spese per {total19:.2f} €; "
            f"collegate a una scrittura {len(linked_notes)} note su {len(notes)} ({entry_count} scritture 1800350026 in 6.1)"
        )
