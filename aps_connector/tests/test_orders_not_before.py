# -*- coding: utf-8 -*-
from datetime import date, datetime, timedelta

from odoo.tests import tagged

from .common import ApsApiCase


@tagged('post_install', '-at_install', 'aps_connector')
class TestOrderNotBefore(ApsApiCase):
    """A customer who cannot take the goods yet: the sales order carries a day before which
    none of its MOs may start. Optional, switched on in the Manufacturing settings."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.switch(True)
        cls.customer = cls.env['res.partner'].create({'name': 'Pergola Co'})
        cls.structure = cls.make_template('Structure')
        cls.post = cls.make_template('Post')
        cls.so = cls.env['sale.order'].create({
            'partner_id': cls.customer.id,
            'order_line': [(0, 0, {'product_id': cls.structure.product_variant_id.id, 'product_uom_qty': 1})],
        })
        cls.structure_mo = cls.make_mo(cls.structure, cls.so.name)
        cls.post_mo = cls.make_mo(cls.post, cls.structure_mo.name)
        cls.stock_mo = cls.make_mo(cls.post, False)

    @classmethod
    def switch(cls, on):
        cls.env['res.config.settings'].create({'group_aps_not_before': on}).execute()

    @classmethod
    def make_mo(cls, template, origin):
        bom = cls.env['mrp.bom'].create({
            'product_tmpl_id': template.id, 'product_qty': 1,
            'operation_ids': [(0, 0, {'name': 'Make', 'workcenter_id': cls.workcenter.id,
                                      'time_cycle_manual': 60, 'sequence': 10})],
        })
        mo = cls.env['mrp.production'].create({
            'product_id': template.product_variant_id.id, 'bom_id': bom.id, 'product_qty': 1,
            'origin': origin, 'date_start': datetime.now() + timedelta(days=1),
        })
        mo.action_confirm()
        return mo

    def sent(self, *mos, **params):
        records = {r['externalId']: r for r in self.call('orders', limit=5000, **params)['records']}
        return [records.get(str(mo.id), {}).get('notBefore', 'not sent') for mo in mos]

    def test_every_mo_of_the_order_carries_the_day(self):
        self.so.aps_not_before = date(2027, 3, 1)
        self.assertEqual(self.sent(self.structure_mo, self.post_mo, self.stock_mo),
                         ['2027-03-01', '2027-03-01', None])

    def test_an_order_without_a_day_is_not_held_back(self):
        self.assertEqual(self.sent(self.structure_mo, self.post_mo), [None, None])

    def test_switched_off_the_day_is_not_sent_or_shown(self):
        self.so.aps_not_before = date(2027, 3, 1)
        self.switch(False)
        self.assertEqual(self.sent(self.structure_mo), [None])
        self.assertNotIn('aps_not_before', self.env['sale.order'].get_view(view_type='form')['arch'])
        self.switch(True)
        self.assertEqual(self.sent(self.structure_mo), ['2027-03-01'])
        self.assertIn('aps_not_before', self.env['sale.order'].get_view(view_type='form')['arch'])

    def test_a_changed_day_reaches_an_incremental_sync(self):
        self.so.aps_not_before = date(2027, 3, 1)
        self.env.flush_all()
        since = datetime.now() + timedelta(hours=1)
        stamp = since.strftime('%Y-%m-%d %H:%M:%S')
        self.assertEqual(self.sent(self.structure_mo, since=stamp), ['not sent'])
        self.env.cr.execute("UPDATE sale_order SET write_date = %s WHERE id = %s",
                            (since + timedelta(minutes=1), self.so.id))
        self.assertEqual(self.sent(self.structure_mo, self.post_mo, since=stamp),
                         ['2027-03-01', '2027-03-01'])

    def test_flipping_the_switch_resends_the_orders_with_a_day(self):
        self.so.aps_not_before = date(2027, 3, 1)
        self.env.flush_all()
        self.env.cr.execute("UPDATE sale_order SET write_date = '2020-01-01' WHERE id = %s", (self.so.id,))
        self.env.invalidate_all()
        self.switch(False)
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertGreater(self.so.write_date, datetime(2021, 1, 1))

    def test_unplanning_skips_an_mo_that_is_not_planned(self):
        # publish sends an MO on hold every time; only the first one has dates to clear
        self.structure_mo.button_plan()
        mos = self.structure_mo | self.post_mo
        self.assertTrue(self.structure_mo.workorder_ids[0].date_start)
        self.assertFalse(self.post_mo.workorder_ids[0].date_start)
        self.assertEqual(mos.clear_aps_dates(), 1)
        self.assertFalse(self.structure_mo.workorder_ids[0].date_start)
        self.assertEqual(mos.clear_aps_dates(), 0)
