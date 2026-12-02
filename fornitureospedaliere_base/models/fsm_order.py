from odoo import api, fields, models


class FSMOrder(models.Model):
    _inherit = "fsm.order"

    # why: one repair needs several visits (2.640 repairs with 2+ visits in the 6.1 history), while
    # fieldservice_repair links the other way round (repair.order.fsm_order_id, one visit → N repairs)
    repair_id = fields.Many2one("repair.order", string="Repair", index="btree_not_null", tracking=True)
    visit_date = fields.Date(index=True)
    # why: hours stay on the visit report and not on timesheets: in 6.1 only 3 of the 25 technicians had an
    # employee and hr_timesheet was never used; a timesheet line needs an employee and a project and carries a cost
    customer_hours = fields.Float(string="Customer Hours")
    lab_hours = fields.Float(string="Lab Hours")
    travel_hours = fields.Float(string="Travel Hours")
    total_hours = fields.Float(compute="_compute_total_hours", store=True, string="Total Hours")
    distance_km = fields.Float(string="Distance (km)", help="Round trip distance from the workshop.")
    travel_duration = fields.Float(string="Travel Duration", help="Round trip driving time in hours.")
    travel_zone = fields.Char(string="Travel Allowance")
    fault_search = fields.Text(string="Fault Search")
    fault_found = fields.Text(string="Fault Found")
    functional_check = fields.Text(string="Functional Check")
    is_partial = fields.Boolean(string="Partial")
    is_completed = fields.Boolean(string="Completed")
    regeneration_value = fields.Float(digits="Product Price", string="Regeneration Value")
    regeneration_picking_id = fields.Many2one("stock.picking", string="Regenerated Products Transfer")
    regeneration_move_ids = fields.One2many(
        "stock.move",
        "fsm_order_id",
        string="Regenerated Products",
        domain=[("picking_id.picking_type_id.code", "=", "internal")],
    )
    used_products_html = fields.Html(string="Products Used", readonly=True, sanitize=True)
    regenerated_products_html = fields.Html(string="Regenerated Products List", readonly=True, sanitize=True)

    @api.depends("customer_hours", "lab_hours", "travel_hours")
    def _compute_total_hours(self):
        for order in self:
            order.total_hours = order.customer_hours + order.lab_hours + order.travel_hours
