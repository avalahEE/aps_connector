# -*- coding: utf-8 -*-
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    group_aps_not_before = fields.Boolean(
        'Do not produce before (APS)',
        implied_group='aps_connector.group_aps_not_before',
    )

    def set_values(self):
        SaleOrder = self.env['sale.order']
        was_on = SaleOrder._aps_not_before_enabled()
        super().set_values()
        if SaleOrder._aps_not_before_enabled() != was_on:
            # an incremental sync resends only the orders written since the last one, and
            # write() skips an unchanged value
            self.env.cr.execute("""
                UPDATE sale_order SET write_date = now() AT TIME ZONE 'UTC'
                 WHERE aps_not_before IS NOT NULL""")
            SaleOrder.invalidate_model(['write_date'])
