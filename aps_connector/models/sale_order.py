# -*- coding: utf-8 -*-
import logging

import pytz
from markupsafe import Markup, escape

from odoo import api, fields, models

_logger = logging.getLogger(__name__)


def sale_orders_by_mo(cr, mo_ids):
    """The sale order each MO belongs to, sub-assemblies included.

    The move that created an MO, or the finished move's destination, carries the
    procurement group and through it the sale order; a child MO reaches the order
    through the move that created it, and an MO with no group at all through its origin
    chain. Used by the orders feed and by the write-back, which posts the order's planned
    completion. Returns {mo_id: {'id', 'name', 'customer'}}.
    """
    if not mo_ids:
        return {}
    cr.execute("""
        WITH RECURSIVE
        -- Path A: created_production_id → PG → sale_id (base)
        -- Path B: move_dest_ids → PG → sale_id (Odoo MO smart button)
        -- Then recurse down to children via stock_move chain
        mo_so AS (
            -- A: stock_move.created_production_id → move's PG → sale_id
            SELECT mp.id, so.id AS sale_order_id, so.name AS sale_order_name, rp.name AS customer_name
            FROM mrp_production mp
            JOIN stock_move sm ON sm.created_production_id = mp.id
            JOIN procurement_group pg ON pg.id = sm.group_id
                AND pg.sale_id IS NOT NULL
            JOIN sale_order so ON so.id = pg.sale_id
            LEFT JOIN res_partner rp ON rp.id = so.partner_id
            WHERE mp.id = ANY(%(ids)s)

            UNION

            -- B: MO → siblings in PG → finished move → move_dest → PG → sale_id
            SELECT mp.id, so.id, so.name, rp.name
            FROM mrp_production mp
            JOIN mrp_production sibling
                ON sibling.procurement_group_id = mp.procurement_group_id
            JOIN stock_move sm ON sm.production_id = sibling.id
            JOIN stock_move_move_rel rel ON rel.move_orig_id = sm.id
            JOIN stock_move dest ON dest.id = rel.move_dest_id
            JOIN procurement_group pg ON pg.id = dest.group_id
                AND pg.sale_id IS NOT NULL
            JOIN sale_order so ON so.id = pg.sale_id
            LEFT JOIN res_partner rp ON rp.id = so.partner_id
            WHERE mp.id = ANY(%(ids)s)

            UNION ALL

            -- Recurse: children via stock_move chain
            SELECT child.id, parent_so.sale_order_id, parent_so.sale_order_name, parent_so.customer_name
            FROM mo_so parent_so
            JOIN stock_move sm ON sm.raw_material_production_id = parent_so.id
                AND sm.created_production_id IS NOT NULL
                AND sm.state != 'cancel'
            JOIN mrp_production child ON child.id = sm.created_production_id
            WHERE child.id = ANY(%(ids)s)
        ),
        -- Path C: origin chain fallback for MOs not found above
        origin_chain AS (
            SELECT mp.id AS original_id, mp.id AS current_id, mp.origin
            FROM mrp_production mp
            WHERE mp.id = ANY(%(ids)s)
              AND mp.id NOT IN (SELECT id FROM mo_so)
              AND mp.origin IS NOT NULL AND mp.origin != ''

            UNION ALL

            SELECT oc.original_id, parent.id, parent.origin
            FROM origin_chain oc
            JOIN mrp_production parent ON parent.name = oc.origin
            WHERE oc.origin LIKE 'WH/MO/%%'
        ),
        origin_so AS (
            SELECT DISTINCT ON (oc.original_id)
                oc.original_id AS id,
                COALESCE(so_pg.id, so_origin.id) AS sale_order_id,
                COALESCE(so_pg.name, so_origin.name) AS sale_order_name,
                COALESCE(rp_pg.name, rp_origin.name) AS customer_name
            FROM origin_chain oc
            JOIN mrp_production ancestor ON ancestor.id = oc.current_id
            -- Try move_dest_ids path on ancestor
            LEFT JOIN mrp_production anc_sibling
                ON anc_sibling.procurement_group_id = ancestor.procurement_group_id
            LEFT JOIN stock_move anc_sm ON anc_sm.production_id = anc_sibling.id
            LEFT JOIN stock_move_move_rel anc_rel ON anc_rel.move_orig_id = anc_sm.id
            LEFT JOIN stock_move anc_dest ON anc_dest.id = anc_rel.move_dest_id
            LEFT JOIN procurement_group pg ON pg.id = anc_dest.group_id
                AND pg.sale_id IS NOT NULL
            LEFT JOIN sale_order so_pg ON so_pg.id = pg.sale_id
            LEFT JOIN res_partner rp_pg ON rp_pg.id = so_pg.partner_id
            -- Try origin = SO name (exact or prefix before '/')
            LEFT JOIN sale_order so_origin
                ON so_origin.name = ancestor.origin
                OR so_origin.name = split_part(ancestor.origin, '/', 1)
            LEFT JOIN res_partner rp_origin ON rp_origin.id = so_origin.partner_id
            WHERE so_pg.id IS NOT NULL OR so_origin.id IS NOT NULL
            ORDER BY oc.original_id
        )
        SELECT id, sale_order_id, sale_order_name, customer_name FROM mo_so
        UNION
        SELECT id, sale_order_id, sale_order_name, customer_name FROM origin_so
    """, {'ids': list(mo_ids)})
    return {
        row['id']: {'id': row['sale_order_id'], 'name': row['sale_order_name'], 'customer': row['customer_name']}
        for row in cr.dictfetchall()
    }


def ship_dates(env, so_ids):
    """When each sale order is due to ship: the scheduled date of its earliest open
    delivery, which sales moves when a customer pushes shipping back, or the order's
    expected date while there is no delivery yet. An order whose deliveries are all done
    is left out, so its MOs keep their own deadline instead of a date long past.
    Returns {sale_order_id: datetime}."""
    so_ids = list(so_ids)
    if not so_ids:
        return {}
    env.cr.execute("""
        SELECT sp.sale_id, MIN(sp.scheduled_date) FILTER (WHERE sp.state NOT IN ('done', 'cancel'))
        FROM stock_picking sp
        JOIN stock_picking_type spt ON spt.id = sp.picking_type_id
        WHERE sp.sale_id = ANY(%s) AND spt.code = 'outgoing'
        GROUP BY sp.sale_id
    """, (so_ids,))
    shipping = dict(env.cr.fetchall())
    dates = {so_id: date for so_id, date in shipping.items() if date}
    # expected_date is computed and not stored
    for so in env['sale.order'].browse([i for i in so_ids if i not in shipping]):
        if so.expected_date:
            dates[so.id] = so.expected_date
    return dates


def not_before_dates(env, so_ids):
    """The day before which each sale order's production may not start, for the orders that
    have one. Empty while the feature is off in the Manufacturing settings, whatever is
    still filled in on the orders. Returns {sale_order_id: date}."""
    so_ids = list(so_ids)
    if not so_ids or not env['sale.order']._aps_not_before_enabled():
        return {}
    env.cr.execute("""
        SELECT id, aps_not_before FROM sale_order WHERE id = ANY(%s) AND aps_not_before IS NOT NULL
    """, (so_ids,))
    return dict(env.cr.fetchall())


def orders_shipping_changed(cr, company_id, since):
    """Sale orders whose delivery was rescheduled, or the order itself edited, since the
    last sync: their MOs did not change, but their deadline did."""
    cr.execute("""
        SELECT DISTINCT so.id
        FROM sale_order so
        LEFT JOIN stock_picking sp ON sp.sale_id = so.id
        WHERE so.company_id = %s AND (so.write_date >= %s OR sp.write_date >= %s)
    """, (company_id, since, since))
    return {row[0] for row in cr.fetchall()}


MONTHS = ('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
          'September', 'October', 'November', 'December')


def long_date(local):
    """December 15th, 2026: spelled out in English whatever the server's locale."""
    day = local.day
    suffix = 'th' if 11 <= day % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(day % 10, 'th')
    return '%s %d%s, %d' % (MONTHS[local.month - 1], day, suffix, local.year)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    aps_planned_finish = fields.Datetime(
        string='Manufacturing complete (APS)',
        copy=False,
        readonly=True,
        help='When APS last planned the last manufacturing order of this sale order to finish',
    )
    aps_late_activity_id = fields.Many2one(
        'mail.activity',
        string='APS late activity',
        copy=False,
        readonly=True,
        ondelete='set null',
        help='The open activity telling the salesperson the plan is later than promised',
    )

    aps_not_before = fields.Date(
        string='Do not produce before (APS)',
        copy=False,
        help='APS does not start any manufacturing order of this sales order, sub-assemblies '
             'included, before this date. Leave it empty to produce as soon as there is capacity.',
    )

    @api.model
    def _aps_not_before_enabled(self):
        group = self.env.ref('aps_connector.group_aps_not_before', raise_if_not_found=False)
        return bool(group) and group in self.env.ref('base.group_user').sudo().implied_ids

    NOTE_MODES = ('NONE', 'MENTION', 'ACTIVITY')
    LATE_SUMMARY = 'Manufacturing planned later than promised'

    @api.model
    def _aps_note_options(self, options):
        """What APS asked for on this publish, with the defaults a connector on its own uses:
        a quiet note when the day changes, nobody told."""
        options = options or {}
        mode = options.get('mode') if options.get('mode') in self.NOTE_MODES else 'NONE'
        unit = 'WEEK' if options.get('unit') == 'WEEK' else 'DAY'
        tz = options.get('timezone') or self.env.company.partner_id.tz or 'UTC'
        try:
            pytz.timezone(tz)
        except pytz.UnknownTimeZoneError:
            _logger.warning('Unknown time zone %r for the sale order note, using UTC', tz)
            tz = 'UTC'
        return {'mode': mode, 'unit': unit, 'tz': tz}

    @api.model
    def aps_note_planned_finish_for(self, mo_ids, options=None):
        """Tell every sale order these MOs belong to when its manufacturing is now planned
        to complete.

        The date is the finish of the last MO of the whole order, sub-assemblies included,
        so it is read over all the order's MOs and not only the ones just written. A move
        inside the same day (or week) is kept but not written about. Returns how many
        orders got a note.
        """
        opts = self._aps_note_options(options)
        Production = self.env['mrp.production']
        cr = self.env.cr
        # the resolver reads the tables directly; the dates just written must be there
        self.env.flush_all()
        touched = {so['id'] for so in sale_orders_by_mo(cr, mo_ids).values() if so['id']}
        if not touched:
            return 0
        companies = Production.browse(mo_ids).mapped('company_id')
        open_mos = Production.search([('state', '!=', 'cancel'), ('company_id', 'in', companies.ids)])
        mos_by_so = {}
        for mo_id, so in sale_orders_by_mo(cr, open_mos.ids).items():
            if so['id'] in touched:
                mos_by_so.setdefault(so['id'], []).append(mo_id)
        noted = 0
        for so_id, ids in mos_by_so.items():
            dates = [mo.date_finished for mo in Production.browse(ids) if mo.date_finished]
            if dates and self.browse(so_id)._aps_note_planned_finish(max(dates), opts):
                noted += 1
        return noted

    def _aps_bucket(self, dt, opts):
        """The day, or the ISO week, an instant falls in on the plant's clock."""
        local = fields.Datetime.context_timestamp(self.with_context(tz=opts['tz']), dt)
        if opts['unit'] == 'WEEK':
            year, week, _ = local.isocalendar()
            return (year, week)
        return local.date()

    def _aps_note_planned_finish(self, planned, opts):
        self.ensure_one()
        planned = planned.replace(second=0, microsecond=0)
        previous = self.aps_planned_finish
        if previous and self._aps_bucket(previous, opts) == self._aps_bucket(planned, opts):
            # moved within the same day or week: remember it, say nothing
            if previous != planned:
                self.write({'aps_planned_finish': planned})
            return False
        self.write({'aps_planned_finish': planned})

        promised = self.commitment_date
        late = bool(promised) and self._aps_bucket(planned, opts) > self._aps_bucket(promised, opts)
        was_late = bool(promised and previous) and self._aps_bucket(previous, opts) > self._aps_bucket(promised, opts)

        # the day on the plant's clock, the one the day and week comparison above uses: in the
        # salesperson's own zone the same plant day could read as two different dates
        show = lambda d: long_date(fields.Datetime.context_timestamp(self.with_context(tz=opts['tz']), d))
        text = 'Manufacturing planned to complete %s' % show(planned)
        if previous:
            text += ', was %s' % show(previous)
        text += '.'
        if late:
            text += ' Later than the promised delivery of %s.' % show(promised)
        elif was_late:
            text += ' Within the promised delivery again.'
        text += ' Planned by APS.'

        # the activity first, so the note below is the last word in the chatter
        if late and opts['mode'] == 'ACTIVITY' and self.user_id:
            self._aps_late_activity(text)
        elif not late:
            self._aps_close_late_activity()

        seller = self.user_id.partner_id
        mention = opts['mode'] == 'MENTION' and late and bool(seller)
        body = escape(text)
        if mention:
            # the same @mention the chatter composer writes, so it reads as one
            body = Markup('<a href="#" data-oe-model="res.partner" data-oe-id="%d">@%s</a> ') % (seller.id, seller.name) + body
        self.message_post(
            body=body,
            message_type='comment',
            subtype_xmlid='mail.mt_note',
            partner_ids=seller.ids if mention else [],
        )
        return True

    def _aps_open_late_activity(self):
        """The order's APS activity if the salesperson has not closed it. A done activity is
        archived, not deleted, so existence alone says nothing."""
        activity = self.aps_late_activity_id.exists()
        if activity and activity.active and not activity.date_done:
            return activity
        return activity.browse()

    def _aps_late_activity(self, text):
        """One open activity per order: update it while the plan stays late, never a second."""
        self.ensure_one()
        activity = self._aps_open_late_activity()
        if activity:
            activity.write({'note': escape(text), 'user_id': self.user_id.id, 'date_deadline': fields.Date.context_today(self)})
            return activity
        activity = self.activity_schedule(
            'mail.mail_activity_data_todo',
            summary=self.LATE_SUMMARY,
            note=escape(text),
            user_id=self.user_id.id,
            date_deadline=fields.Date.context_today(self),
        )
        self.write({'aps_late_activity_id': activity.id})
        return activity

    def _aps_close_late_activity(self):
        self.ensure_one()
        activity = self._aps_open_late_activity()
        if activity:
            activity.action_feedback(feedback='Back within the promised delivery')
        if self.aps_late_activity_id:
            self.write({'aps_late_activity_id': False})
