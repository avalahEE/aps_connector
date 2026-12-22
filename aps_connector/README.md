# APS Connector for Odoo

Odoo module that provides a JSON-RPC API for bi-directional integration with [APS 4 Manufacturing](https://aps4mfg.com) (Advanced Planning and Scheduling).

## What it does

The APS Connector exposes Odoo manufacturing data to APS 4 Manufacturing for scheduling, and writes optimized schedules back to Odoo.

**Read from Odoo:**
- Manufacturing Orders (with Sale Order linkage, components, parent/child MO hierarchy). An MO made for a
  sale order is due when the order ships: the scheduled date of its open delivery, or the order's expected
  date before there is one. "On hold for APS" on the MO keeps it and its sub-assemblies out of the plan.
  With "Do not produce before (APS)" switched on in the Manufacturing settings, a sales order can carry a
  date before which APS does not start any of its MOs.
- Operations / Work Orders (with dependencies, resource assignments, date ranges)
- Work Centers (with calendars, capacity, efficiency, alternative resources)
- Calendars (week patterns with shift definitions)
- Calendar Exceptions (leaves, holidays)
- Products (manufactured/purchased items)
- Bills of Materials the open manufacturing orders reach, sub-assemblies included
- Maintenance requests (blocking maintenance windows)
- Inventory levels, and purchase order lines of stocked products while a receipt is still open for them

**Write back to Odoo:**
- Scheduled start/finish dates on work orders
- Conflict detection using `write_date` to prevent overwriting concurrent changes
- Material re-reservation for rescheduled work orders
- Unplanning work orders APS deliberately left out, when the planner asks for it on publish
- A note on the sale order when the planned completion of its last MO moves to another day or week, sub-assemblies included; APS's settings decide whether the salesperson is @mentioned or given an activity when the plan is later than the promised delivery. The date is kept in `Manufacturing complete (APS)` on the order
  (an operation arrives with no dates and the whole MO is unplanned, Odoo's own way; orders
  that have started or finished are left alone)

## Installation

1. Clone the appropriate branch into your Odoo addons directory:
   ```bash
   git clone -b 19.0 git@github.com:avalahEE/aps_connector.git   # 18.0 or 17.0 for those releases
   ```
2. Restart Odoo and update the apps list
3. Install the **APS Connector** module

## Configuration

1. Go to **Manufacturing > Configuration > APS Settings**
2. Set the API key (stored as SHA-256 hash)

The same page shows the installed connector version, which is what support will ask for.

## Technical Details

- Uses raw SQL for bulk reads to maximize performance
- API key authentication with SHA-256 hashing and constant-time comparison
- Rate limiting (IP and API key prefix based) to protect against brute force
- Supports incremental sync via `write_date` filtering
- All responses use camelCase field names matching APS TypeScript entities
- Sale Order linkage follows the `sale_mrp` chain (`procurement_group` -> `stock_move` -> `created_production_id`), with recursive resolution for sub-MOs

## Dependencies

`base`, `mrp`, `sale_mrp`, `stock`, `purchase`, `resource`

## License

LGPL-3
