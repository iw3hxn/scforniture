"""Step «credit_calls»: the 6.1 payment reminder calls (account_due_list, credit.phonecall).

6.1 shape (measured on the 01/12/2026 dump): 397 credit_phonecall, 2020-2024 and 1 in 2026, all on a partner, none on
an invoice, no description; name («PEC SOLLECITO», «pratica avvocato»), date, state (394 done, 3 open), duration in
hours, next action date, user.

19 (Carlo, 07/12/2026: the OCA module, activities rather than notes):
- a done call → OCA account_invoice_overdue_reminder «overdue.reminder.action», type Phone, on the commercial
  partner, with date and user of 6.1 and the call in the result notes: the reminder history the accountant keeps
  adding to from 19;
- an open call → an activity «Call» on the customer, due on the 6.1 next action date (or the call date), assigned to
  the 6.1 user.
Earlier runs wrote the calls as chatter notes: those notes are removed.
"""

import logging

from markupsafe import Markup

_logger = logging.getLogger("fo_etl")


class CreditCallStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env

    def _remove_old_notes(self):
        """The first version (07/12/2026) bound credit_phonecall_<id> to a mail.message: undo it."""
        data = self.env["ir.model.data"].search([("module", "=", "fo61"), ("name", "=like", "credit\\_phonecall\\_%"),
                                                 ("model", "=", "mail.message")])
        if data:
            self.env["mail.message"].browse(data.mapped("res_id")).exists().unlink()
            data.unlink()
            self.etl._maps.pop("credit_phonecall", None)
            _logger.info("credit_calls: %s old notes removed", len(data))

    def run(self):
        self._remove_old_notes()
        done = self.etl.id_map("credit_phonecall")
        users = self.etl.id_map("res_users")
        call_type = self.env.ref("mail.mail_activity_data_call")
        partner_model = self.env["ir.model"]._get_id("res.partner")
        Action = self.env["overdue.reminder.action"]
        Activity = self.env["mail.activity"].with_context(mail_activity_quick_update=True, mail_notrack=True)
        actions, activities = [], []
        for call in self.etl.rows("SELECT * FROM credit_phonecall ORDER BY date, id"):
            if call["id"] in done:
                continue
            partner = self.env["res.partner"].browse(self.etl.new_id("res_partner", call["partner_id"])).commercial_partner_id
            if not partner:
                self.etl.issue("credit_call_partner_missing", "credit_phonecall", call["id"], call["name"] or "", "partner 6.1 non migrato")
                continue
            user_id = users.get(call["user_id"]) or users.get(call["create_uid"]) or self.env.uid
            details = []
            if call["duration"]:
                details.append(f"durata {round(call['duration'] * 60)} min")
            if call["date_action_next"]:
                details.append(f"prossima azione {call['date_action_next']:%d/%m/%Y}")
            notes = Markup("<p>%s</p>") % (call["name"] or "")
            if details:
                notes += Markup("<p>%s</p>") % "; ".join(details)
            if call["state"] == "done":
                record = Action.create({
                    "commercial_partner_id": partner.id,
                    "partner_id": partner.id,
                    "date": (call["date"] or call["create_date"]).date(),
                    "user_id": user_id,
                    "reminder_type": "phone",
                    "result_notes": notes,
                    "company_id": self.env.company.id,
                })
                actions.append((call["id"], record.id))
            else:
                deadline = call["date_action_next"] or call["date"] or call["create_date"]
                record = Activity.create({
                    "res_model_id": partner_model,
                    "res_id": partner.id,
                    "activity_type_id": call_type.id,
                    "summary": (call["name"] or "Sollecito pagamento")[:100],
                    "note": notes,
                    "date_deadline": deadline.date() if hasattr(deadline, "date") else deadline,
                    "user_id": user_id,
                })
                activities.append((call["id"], record.id))
        self.etl.bind("credit_phonecall", "overdue.reminder.action", actions)
        self.etl.bind("credit_phonecall", "mail.activity", activities)
        _logger.info("credit_calls: %s phone reminders, %s open call activities", len(actions), len(activities))
