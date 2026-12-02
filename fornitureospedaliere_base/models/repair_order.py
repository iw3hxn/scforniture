from odoo import api, fields, models

# 6.1 repair_center states: the 19 state keeps the workflow, this keeps the exact step for the history
LEGACY_REPAIR_STATES = [
    ("draft", "Quotation"),
    ("confirmed", "Confirmed"),
    ("analyzing", "Under Examination"),
    ("processed", "Processed"),
    ("wait_confirmation", "Waiting for Customer Confirmation"),
    ("ready", "Ready to Repair"),
    ("under_repair", "Under Repair"),
    ("wait_delivery", "Waiting to Deliver to Customer"),
    ("wait_outgo", "Waiting for Outgo"),
    ("2binvoiced", "To Be Invoiced"),
    ("sending2manu", "Waiting to Deliver to Supplier"),
    ("wait_reception", "Waiting to Receive from Supplier"),
    ("invoice_except", "Invoice Exception"),
    ("done", "Done"),
    ("cancel", "Cancelled"),
]


class RepairOrder(models.Model):
    _inherit = "repair.order"

    visit_ids = fields.One2many("fsm.order", "repair_id", string="Visits")
    visit_count = fields.Integer(compute="_compute_visit_count")
    equipment_id = fields.Many2one("fsm.equipment", string="Equipment", index="btree_not_null", tracking=True)
    fsm_location_id = fields.Many2one(
        "fsm.location", string="Service Location", index="btree_not_null", help="Hospital site or ward where the equipment is serviced."
    )
    fault_description = fields.Text(string="Reported Fault")
    repair_note = fields.Text(string="Repair Notes", help="Notes printed on the invoice of the repair.")
    customer_ref = fields.Char(string="Customer Reference")
    customer_ref_date = fields.Date(string="Customer Reference Date")
    electronic_order_number = fields.Char(string="Electronic Order Number")
    electronic_order_date = fields.Date(string="Electronic Order Date")
    cig = fields.Char(string="CIG", help="Tender identification code (Codice Identificativo Gara).")
    convention_code = fields.Char(string="Convention Code")
    contact_name = fields.Char(string="Contact")
    contact_phone = fields.Char(string="Contact Phone")
    contact_email = fields.Char(string="Contact Email")
    repair_end_date = fields.Date(string="Repair End Date", tracking=True)
    delay_days = fields.Integer(
        string="Working Days", help="Working days between the customer request and the end of the repair, as computed by OpenERP 6.1."
    )
    payment_issue = fields.Selection(
        [("no", "No"), ("yes_authorized", "Yes - Service Authorized")], string="Customer with Payment Issues"
    )
    legacy_invoice_method = fields.Selection(
        [("none", "No Invoice"), ("b4repair", "Before Repair"), ("after_repair", "After Repair")], string="Invoice Method"
    )
    legacy_state = fields.Selection(LEGACY_REPAIR_STATES, string="OpenERP 6.1 State", readonly=True)
    intervention_tag_ids = fields.Many2many(
        "fsm.tag", "repair_order_fsm_tag_rel", "repair_id", "tag_id", string="Intervention Types"
    )
    agreement_id = fields.Many2one("agreement", string="Contract", index="btree_not_null")
    agreement_type_id = fields.Many2one("agreement.type", string="Contract Type")
    quotation_id = fields.Many2one("sale.order", string="Quotation", copy=False, help="Repair quotation sent to the customer.")
    total_hours = fields.Float(compute="_compute_total_hours", string="Total Hours")

    @api.depends("visit_ids")
    def _compute_visit_count(self):
        counts = dict(self.env["fsm.order"]._read_group([("repair_id", "in", self.ids)], ["repair_id"], ["__count"]))
        for repair in self:
            repair.visit_count = counts.get(repair, 0)

    @api.depends("visit_ids.customer_hours", "visit_ids.lab_hours", "visit_ids.travel_hours")
    def _compute_total_hours(self):
        for repair in self:
            repair.total_hours = sum(repair.visit_ids.mapped("total_hours"))

    def action_view_visits(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("fieldservice.action_fsm_operation_order")
        action["domain"] = [("repair_id", "=", self.id)]
        action["context"] = {
            "default_repair_id": self.id,
            "default_location_id": self.fsm_location_id.id,
            "default_equipment_ids": self.equipment_id.ids,
            "default_agreement_id": self.agreement_id.id,
        }
        return action

    def _get_sale_order_values(self):
        # why: in 6.1 the orders made from a repair went to the company repair shop (Assistenza) and took the
        # repair's number («26/0957» for RO 26/0957: 34.082 orders, none in the «/A» series, which is for the
        # direct Assistenza quotations only); in 19 the shop is a sale order type, which also gives the team
        values = super()._get_sale_order_values()
        sale_type = self.company_id.repair_sale_type_id
        if sale_type:
            values["type_id"] = sale_type.id
        values["name"] = self.name
        return values
