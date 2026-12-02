"""19.0.1.1.0: the numbering of a sales team (crm.team.order_sequence_id) and the company «Repair Sales Team»
(res.company.repair_team_id) move to OCA sale order types.

Each team with its own sequence gets a sale order type with that team and sequence (an existing type of the team is
reused), and the company points to the type of its repair team. The old columns stay in the table: nothing is lost.
"""

import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)


def _team_type(env, team, sequence_id=False):
    Type = env["sale.order.type"].with_context(active_test=False)
    sale_type = Type.search([("team_id", "=", team.id), ("company_id", "in", (False, team.company_id.id))], limit=1)
    if not sale_type:
        sale_type = Type.create({"name": team.name, "team_id": team.id, "sequence_id": sequence_id, "company_id": team.company_id.id})
        _logger.info("sale order type «%s» created from the sales team", sale_type.name)
    elif sequence_id and not sale_type.sequence_id:
        sale_type.sequence_id = sequence_id
    return sale_type


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    if column_exists(cr, "crm_team", "order_sequence_id"):
        cr.execute("SELECT id, order_sequence_id FROM crm_team WHERE order_sequence_id IS NOT NULL")
        for team_id, sequence_id in cr.fetchall():
            _team_type(env, env["crm.team"].browse(team_id), sequence_id)
    if column_exists(cr, "res_company", "repair_team_id"):
        cr.execute("SELECT id, repair_team_id FROM res_company WHERE repair_team_id IS NOT NULL AND repair_sale_type_id IS NULL")
        for company_id, team_id in cr.fetchall():
            company = env["res.company"].browse(company_id)
            company.repair_sale_type_id = _team_type(env, env["crm.team"].browse(team_id))
            _logger.info("company %s: repair order type «%s»", company.name, company.repair_sale_type_id.name)
