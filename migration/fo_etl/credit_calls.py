"""Step «credit_calls»: the 6.1 payment reminder calls (account_due_list, credit.phonecall) as notes on the customer.

6.1 shape (measured on the 01/12/2026 dump): 397 credit_phonecall, 2020-2024 and 1 in 2026, all on a partner, none on
an invoice, no description; name («PEC SOLLECITO», «pratica avvocato»), date, state (open / done), duration in hours,
next action date, user. OCA account_due_list 19.0 has no phone calls: each call becomes an internal note on the
customer's chatter, dated and signed as in 6.1, so the reminder history stays where the accountant looks for it.
"""

import logging

from markupsafe import Markup, escape

_logger = logging.getLogger("fo_etl")

STATES = {"open": "da fare", "done": "fatta", "cancel": "annullata", "draft": "bozza", "pending": "in attesa"}


class CreditCallStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env

    def run(self):
        done = self.etl.id_map("credit_phonecall")
        users = self.etl.id_map("res_users")
        note = self.env.ref("mail.mt_note")
        Message = self.env["mail.message"]
        pairs, created = [], 0
        for call in self.etl.rows("SELECT * FROM credit_phonecall ORDER BY date, id"):
            if call["id"] in done:
                continue
            partner = self.env["res.partner"].browse(self.etl.new_id("res_partner", call["partner_id"])).commercial_partner_id
            if not partner:
                self.etl.issue("credit_call_partner_missing", "credit_phonecall", call["id"], call["name"] or "", "partner 6.1 non migrato")
                continue
            user = self.env["res.users"].browse(users.get(call["user_id"]) or users.get(call["create_uid"]) or self.env.uid)
            details = [f"stato: {STATES.get(call['state'], call['state'])}"]
            if call["duration"]:
                details.append(f"durata: {round(call['duration'] * 60)} min")
            if call["date_action_next"]:
                details.append(f"prossima azione: {call['date_action_next']:%d/%m/%Y}")
            body = Markup("<p><b>Telefonata di sollecito (OpenERP 6.1)</b>: %s</p><p>%s</p>") % (
                call["name"] or "", "; ".join(details))
            if call["description"]:
                body += Markup("<p>%s</p>") % Markup("<br/>").join(escape(line) for line in call["description"].splitlines())
            message = Message.create({
                "model": "res.partner",
                "res_id": partner.id,
                "body": body,
                "date": call["date"] or call["create_date"],
                "author_id": user.partner_id.id,
                "message_type": "comment",
                "subtype_id": note.id,
                "is_internal": True,
            })
            pairs.append((call["id"], message.id))
            created += 1
        self.etl.bind("credit_phonecall", "mail.message", pairs)
        _logger.info("credit_calls: %s notes created", created)
