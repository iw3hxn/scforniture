"""Step «tools»: the 6.1 tools set up by hand, recreated on the 19 models (moduli_61_19.md A5, A6, D8).

Run it last, after «access»/«settings»: from here on the audit log records every write of the rules below, and the
VAT check refuses a second partner with the same VAT, so no ETL step may come after it.

A5 - 6.1 audittrail: 12 rules → OCA auditlog. One rule per 19 model (auditlog allows one): 6.1 «Indirizzi»
     (res.partner.address) is now res.partner and joins «Partner»; 6.1 «Fatture» (account.invoice, draft in 6.1)
     is now account.move and joins «Registrazione Contabile»; «CRM» has no model (crm not installed). Full log
     (old and new value, as 6.1 did), on write and delete as in 6.1. The 6.1 history (189.767 rows) is not
     imported: it stays readable in the 6.1 database kept read-only.
A6 - 6.1 mass_editing: 12 actions → OCA server_action_mass_edit, one server action per 6.1 action on the 19 model,
     shown in the «Action» menu of the list. A 6.1 field without a 19 equivalent, or read-only in 19 (states:
     the mass edit would skip the workflow), is left out; an action left without fields, or whose model does not
     exist in 19, is not created. Every left-out field and action is an issue.
D8 - partner_vat_unique: the check is switched on (Settings › Contacts › «Partner VAT Unique»). The 10 groups of
     main partners sharing a VAT measured by «partners_extra» stay as they are until merged by hand; the check
     only refuses a new duplicate, or a VAT change that creates one.
"""

import logging

from .common import QUIET

_logger = logging.getLogger("fo_etl")

# 6.1 model → 19 model (None: no equivalent in 19)
MODELS = {
    "account.invoice": "account.move",
    "res.partner.address": "res.partner",
    "account.fiscalyear": "account.fiscal.year",
    "ir.sequence_recovery": None,
    "account.tax.code": None,
    "crm.lead": "crm.lead",
}
# (6.1 model, 6.1 field) → 19 field (None: no equivalent)
FIELDS = {
    ("stock.move", "prodlot_id"): None,  # lots live on the move lines in 19
    ("stock.move", "product_qty"): "product_uom_qty",
    ("stock.move", "product_uos"): None,
    ("account.account", "parent_id"): None,  # 19 has no account hierarchy
    ("account.account", "type"): "account_type",
    ("repair.order", "data_ordine"): "customer_ref_date",
    ("repair.order", "numero_ordine"): "electronic_order_number",
    ("repair.order", "machine_id"): "equipment_id",
    ("account.invoice", "payment_term"): "invoice_payment_term_id",
    ("account.move.line", "payment_term_type"): None,
    ("account.fiscalyear", "state"): None,  # 19 closes a year with lock dates, not a state
}
# the 6.1 DDT number and date were picking fields; in 19 they are on the delivery note
MASS_MODEL = {("stock.picking", "ddt_date"): ("stock.delivery.note", "date"), ("stock.picking", "ddt_number"): ("stock.delivery.note", "name")}
AUDIT_FLAGS = ("log_read", "log_write", "log_unlink", "log_create")
GROUPS = {2: "base.group_system"}  # 6.1 «Administration / Configuration»


class ToolsStep:
    def __init__(self, etl):
        self.etl = etl
        self.env = etl.env
        self.report = []

    def run(self):
        self.audit_rules()
        self.mass_edit()
        self.vat_unique()
        for line in self.report:
            _logger.info("tools: %s", line)

    def _model(self, model61):
        model19 = MODELS.get(model61, model61)
        if not model19 or model19 not in self.env:
            return False
        return self.env["ir.model"]._get(model19)

    # ---------------------------------------------------------------- A5
    def audit_rules(self):
        rows = self.etl.rows(
            """SELECT r.*, m.model FROM audittrail_rule r JOIN ir_model m ON m.id = r.object_id
               ORDER BY r.state = 'subscribed' DESC, r.id"""
        )
        Rule = self.env["auditlog.rule"].with_context(active_test=False)
        done = self.etl.id_map("audittrail_rule")
        created = merged = skipped = 0
        for row in rows:
            if row["id"] in done:
                rule = Rule.browse(done[row["id"]]).exists()
                if rule and row["state"] == "subscribed" and rule.state == "draft":
                    rule.set_to_confirmed()  # a rule put back to draft (e.g. while other steps ran) is confirmed again
                continue
            model = self._model(row["model"])
            if not model:
                self.etl.issue("audit_rule_no_model", "audittrail_rule", row["id"], row["name"], f"modello 6.1 {row['model']} senza equivalente in 19: regola non creata")
                skipped += 1
                continue
            flags = {flag: bool(row[flag]) for flag in AUDIT_FLAGS}
            rule = Rule.search([("model_id", "=", model.id)], limit=1)
            if rule:
                # why: auditlog allows one rule per model; the 6.1 rule adds its flags to the one already there
                rule.write({flag: True for flag, value in flags.items() if value and not rule[flag]})
                self.etl.issue("audit_rule_merged", "audittrail_rule", row["id"], row["name"],
                               f"{row['model']} ({row['state']} in 6.1) è {model.model} in 19: unita alla regola «{rule.name}»")
                merged += 1
            else:
                rule = Rule.create({"name": row["name"], "model_id": model.id, "log_type": "full", **flags})
                if row["state"] == "subscribed":
                    rule.set_to_confirmed()
                created += 1
            self.etl.bind("audittrail_rule", "auditlog.rule", [(row["id"], rule.id)])
        rules = Rule.search([])
        self.report.append(
            f"regole di audit: 6.1 {len(rows)}, create ora {created}, unite {merged}, senza modello {skipped}; "
            f"in 19 {len(rules)} ({len(rules.filtered(lambda r: r.state == 'confirmed'))} attive: {', '.join(rules.mapped('model_id.model'))})"
        )

    # ---------------------------------------------------------------- A6
    def _mass_fields(self, model61, fields61):
        """19 model and its fields for a 6.1 mass edit action, with the 6.1 fields left out and why."""
        model19, names, left_out = None, [], []
        for field61 in fields61:
            target_model, target = MASS_MODEL.get((model61, field61), (None, None))
            if not target_model:
                target_model = MODELS.get(model61, model61)
                target = FIELDS.get((model61, field61), field61)
            model19 = model19 or target_model
            field = self.env["ir.model.fields"]._get(target_model, target) if target and target_model in self.env else False
            if not field:
                left_out.append(f"{field61} (nessun campo in 19)")
            elif field.readonly:
                left_out.append(f"{field61} → {target} (in sola lettura in 19)")
            else:
                names.append(field)
        return model19, names, left_out

    def mass_edit(self):
        rows = self.etl.rows(
            """SELECT o.id, o.name, m.model,
                      array_remove(array_agg(DISTINCT f.name), NULL) AS fields,
                      array_remove(array_agg(DISTINCT g.res_groups_id), NULL) AS groups
               FROM mass_object o JOIN ir_model m ON m.id = o.model_id
               LEFT JOIN mass_field_rel r ON r.mass_id = o.id LEFT JOIN ir_model_fields f ON f.id = r.field_id
               LEFT JOIN mass_object_res_groups_rel g ON g.mass_object_id = o.id
               GROUP BY o.id, o.name, m.model ORDER BY o.id"""
        )
        done = self.etl.id_map("mass_object")
        Action = self.env["ir.actions.server"]
        items = []
        for row in rows:
            if row["id"] in done:
                continue
            model19, fields19, left_out = self._mass_fields(row["model"], sorted(row["fields"]))
            model = self.env["ir.model"]._get(model19) if model19 and model19 in self.env else False
            if not model:
                self.etl.issue("mass_edit_no_model", "mass_object", row["id"], row["name"], f"modello 6.1 {row['model']} senza equivalente in 19: azione non creata")
                continue
            if left_out:
                self.etl.issue("mass_edit_field_left_out", "mass_object", row["id"], row["name"], "campi non portati: " + ", ".join(left_out))
            if not fields19:
                self.etl.issue("mass_edit_no_field", "mass_object", row["id"], row["name"], f"nessun campo modificabile su {model.model}: azione non creata")
                continue
            groups = [self.env.ref(GROUPS[g]).id for g in row["groups"] if g in GROUPS]
            items.append((row["id"], {
                "name": row["name"],
                "model_id": model.id,
                "state": "mass_edit",
                "binding_model_id": model.id,
                "binding_view_types": "list,form",
                "group_ids": [(6, 0, groups)],
                "mass_edit_line_ids": [(0, 0, {"sequence": seq, "field_id": field.id}) for seq, field in enumerate(fields19, 1)],
            }))
        self.etl.create_batch("mass_object", "ir.actions.server", items, context=QUIET)
        actions = Action.browse(list(self.etl.id_map("mass_object").values()))
        self.report.append(
            f"modifiche massive: 6.1 {len(rows)}, in 19 {len(actions)}: "
            + "; ".join(f"{a.name} ({a.model_id.model}: {', '.join(a.mass_edit_line_ids.field_id.mapped('name'))})" for a in actions)
        )

    # ---------------------------------------------------------------- D8
    def vat_unique(self):
        if "partner_vat_unique" not in self.env["res.config.settings"]._fields:
            self.report.append("partner_vat_unique non installato: controllo P.IVA unica non attivato")
            return
        param = self.env["ir.config_parameter"].sudo()  # why: system parameter, the step runs as superuser anyway
        was = param.get_param("partner_vat_unique.partner_vat_unique")
        param.set_param("partner_vat_unique.partner_vat_unique", "True")
        self.report.append(f"controllo P.IVA unica (partner_vat_unique): {'già attivo' if was else 'attivato ora'}")
