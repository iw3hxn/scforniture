from odoo import api, fields, models


class FSMEquipment(models.Model):
    _inherit = "fsm.equipment"

    serial_number = fields.Char(
        index="btree_not_null",
        tracking=True,
        help="Manufacturer serial number of the device. Kept here when the device has no lot in stock.",
    )
    inventory_code = fields.Char(index="btree_not_null", tracking=True, help="Inventory number assigned by the hospital.")
    internal_code = fields.Char(help="Internal code of the device.")
    model = fields.Char()
    test_date = fields.Date(string="Acceptance Test Date")
    warranty_end_date = fields.Date(tracking=True)
    supplier_id = fields.Many2one("res.partner", string="Supplier")
    repair_ids = fields.One2many("repair.order", "equipment_id", string="Repairs")
    repair_count = fields.Integer(compute="_compute_repair_count")

    @api.depends("repair_ids")
    def _compute_repair_count(self):
        counts = dict(self.env["repair.order"]._read_group([("equipment_id", "in", self.ids)], ["equipment_id"], ["__count"]))
        for equipment in self:
            equipment.repair_count = counts.get(equipment, 0)

    def action_view_repairs(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("repair.action_repair_order_tree")
        action["domain"] = [("equipment_id", "=", self.id)]
        action["context"] = {"default_equipment_id": self.id, "default_fsm_location_id": self.current_location_id.id}
        return action
