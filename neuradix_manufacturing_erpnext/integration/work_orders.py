"""Read-only Work Order list, detail and deletion markers for one authorized site.

Selection always runs through ``frappe.get_list`` (role DocPerm plus this app's permission
hooks) with explicit site filters. Exact values are then read for the selected names with
``CAST(... AS CHAR)`` because Frappe's MariaDB driver converts DECIMAL columns to float.
Both reads run in the request's transaction; under MariaDB's default REPEATABLE READ
isolation they see one snapshot (Frappe does not override the isolation level).

The detail read also reports facts of the order's own BOM, production item, stock unit and
Production Plan row that output recording needs (EN-03, ADR-0010), and its components' tracking
flags and required-items version (ADR-0012). They are read server-side by
name, without the linked DocTypes' permissions (the Reader holds Work Order read only), and only
after the order itself passed the permission checks. Nothing here takes a lock: a locking read of
the plan row could deadlock with a concurrent posting (ADR-0010 validation).
"""

import json
from decimal import Decimal

import frappe

from neuradix_manufacturing_erpnext.integration import erp_settings, scope
from neuradix_manufacturing_erpnext.integration import fingerprint as fp
from neuradix_manufacturing_erpnext.integration import required_items as ri
from neuradix_manufacturing_erpnext.integration import serialization as ser
from neuradix_manufacturing_erpnext.integration.constants import (
    CONTRACT_VERSION,
    NOT_FOUND_MESSAGE,
    NOT_PERMITTED_MESSAGE,
    SCHEMA_WORK_ORDER_DELETION_PAGE,
    SCHEMA_WORK_ORDER_DETAIL,
    SCHEMA_WORK_ORDER_PAGE,
)

CURSOR_WORK_ORDERS = "work_orders"
CURSOR_DELETIONS = "work_order_deletions"
SELECT_FIELDS = ["name", "modified", "company", "docstatus", "fg_warehouse", "wip_warehouse"]

WORK_ORDER_COLUMNS = """
    name, modified, docstatus, status, company, production_item, item_name, bom_no, stock_uom,
    CAST(qty AS CHAR) AS qty,
    CAST(produced_qty AS CHAR) AS produced_qty,
    CAST(material_transferred_for_manufacturing AS CHAR) AS material_transferred,
    CAST(process_loss_qty AS CHAR) AS process_loss_qty,
    CAST(disassembled_qty AS CHAR) AS disassembled_qty,
    wip_warehouse, fg_warehouse, source_warehouse, scrap_warehouse,
    planned_start_date, planned_end_date, actual_start_date, actual_end_date,
    expected_delivery_date, amended_from, sales_order, production_plan, material_request, project,
    use_multi_level_bom, skip_transfer, transfer_material_against, has_serial_no, has_batch_no,
    creation, from_wip_warehouse, track_semi_finished_goods, production_plan_item,
    production_plan_sub_assembly_item
"""
# Order reference field: (row DocType, planned quantity field, row warehouse field, row type).
PLAN_ROWS = {
    "production_plan_item": (
        "Production Plan Item",
        "planned_qty",
        "warehouse",
        "production_plan_item",
    ),
    "production_plan_sub_assembly_item": (
        "Production Plan Sub Assembly Item",
        "qty",
        "fg_warehouse",
        "sub_assembly_item",
    ),
}
# Isolation levels under which a transaction's plain reads all see one snapshot (InnoDB).
SNAPSHOT_ISOLATION = frozenset({"REPEATABLE-READ", "SERIALIZABLE"})


class ContractDataError(Exception):
    """Stored ERP data cannot be represented by the contract.

    Frappe returns HTTP 500. The page fails rather than silently skipping a record, so the
    consumer's watermark cannot advance past data it never received.
    """


def _invalid(exc):
    raise frappe.ValidationError(str(exc)) from exc


def _serialize(name, build):
    try:
        return build()
    except ser.ContractValueError as exc:
        raise ContractDataError(f"Work Order {name}: {exc}") from exc


def require_role_read():
    """Every method requires the role's Work Order read DocPerm, including deletion markers."""
    if not frappe.has_permission("Work Order", "read"):
        raise frappe.PermissionError(NOT_PERMITTED_MESSAGE)


def _visible_amendment_sources(site, rows):
    """Names referenced by ``amended_from`` that are themselves in this site's scope.

    An amendment may point at a cancelled order in another site or Company; that name is not
    disclosed.
    """
    names = sorted({row.amended_from for row in rows if row.amended_from})
    if not names:
        return set()
    return set(
        frappe.get_all(
            "Work Order",
            filters=[*scope.list_filters(site), ["name", "in", names]],
            pluck="name",
        )
    )


def read_context(site):
    zone_name = frappe.utils.get_system_timezone()
    try:
        zone = ser.system_zone(zone_name)
    except ser.ContractValueError as exc:
        _invalid(exc)
    return zone, {
        "source": {"system": "erpnext", "instance": frappe.local.site, "erp_time_zone": zone_name},
        "site": site.as_contract(),
        "generated_at": ser.erp_timestamp(frappe.utils.now_datetime(), zone),
    }


def select_orders(site, extra_filters=None, or_filters=None, limit=None):
    """Permission-checked selection of in-scope Work Order rows ordered by (modified, name)."""
    if not site.warehouses:
        return []
    rows = frappe.get_list(
        "Work Order",
        fields=SELECT_FIELDS,
        filters=scope.list_filters(site) + (extra_filters or []),
        or_filters=or_filters,
        order_by="modified asc, name asc",
        limit_page_length=limit,
    )
    return rows


def _fetch(names):
    if not names:
        return {}
    rows = frappe.db.sql(
        f"select {WORK_ORDER_COLUMNS} from `tabWork Order` where name in %(names)s",
        {"names": tuple(names)},
        as_dict=True,
    )
    return {row.name: row for row in rows}


def _summary(row, zone, visible_sources):
    amended_from = row.amended_from if row.amended_from in visible_sources else None
    return {
        "name": row.name,
        "version": ser.erp_version(row.modified),
        "modified_at": ser.erp_timestamp(row.modified, zone),
        "lifecycle": ser.lifecycle(row.docstatus),
        "status": ser.work_order_status(row.status),
        "erp_status": row.status or "",
        "company": row.company,
        "production_item": {
            "item_code": row.production_item,
            "item_name": ser.optional_text(row.item_name),
        },
        "bom_no": row.bom_no,
        "stock_uom": ser.optional_text(row.stock_uom),
        "quantities": {
            "planned": ser.exact_decimal(row.qty),
            "produced": ser.exact_decimal(row.produced_qty),
            "material_transferred": ser.exact_decimal(row.material_transferred),
            "process_loss": ser.exact_decimal(row.process_loss_qty),
            "disassembled": ser.exact_decimal(row.disassembled_qty),
        },
        "warehouses": {
            "wip": ser.optional_text(row.wip_warehouse),
            "fg": row.fg_warehouse,
            "source": ser.optional_text(row.source_warehouse),
            "scrap": ser.optional_text(row.scrap_warehouse),
        },
        "planned_start_at": ser.erp_timestamp(row.planned_start_date, zone),
        "planned_end_at": ser.erp_timestamp(row.planned_end_date, zone),
        "actual_start_at": ser.erp_timestamp(row.actual_start_date, zone),
        "actual_end_at": ser.erp_timestamp(row.actual_end_date, zone),
        "expected_delivery_date": ser.erp_date(row.expected_delivery_date),
        "amended_from": ser.optional_text(amended_from),
        "references": {
            "sales_order": ser.optional_text(row.sales_order),
            "production_plan": ser.optional_text(row.production_plan),
            "material_request": ser.optional_text(row.material_request),
            "project": ser.optional_text(row.project),
        },
    }


def list_work_orders(site, cursor=None, modified_since=None, page_size=None):
    require_role_read()
    try:
        size = ser.page_size(page_size)
        if cursor and modified_since:
            raise ser.ContractValueError("Use either cursor or modified_since, not both")
        zone, envelope = read_context(site)
        extra, or_filters = [], None
        if cursor:
            position, name = ser.decode_cursor(cursor, CURSOR_WORK_ORDERS, site.site_id)
            # (modified, name) > (position, name) expressed as AND plus one OR group.
            extra.append(["modified", ">=", position])
            or_filters = [["modified", ">", position], ["name", ">", name]]
        elif modified_since:
            extra.append(["modified", ">=", ser.parse_since(modified_since, zone)])
    except ser.ContractValueError as exc:
        _invalid(exc)

    rows = select_orders(site, extra, or_filters, limit=size + 1)
    scanned = rows[:size]
    next_cursor = None
    if len(rows) > size:
        last = scanned[-1]
        next_cursor = ser.encode_cursor(
            CURSOR_WORK_ORDERS, site.site_id, ser.erp_version(last.modified), last.name
        )
    # Defence in depth: the filters already express membership; a shared record never escapes.
    names = [row.name for row in scanned if scope.contains(site, row)]
    data = _fetch(names)
    sources = _visible_amendment_sources(site, data.values())
    items = [
        _serialize(name, lambda row=data[name]: _summary(row, zone, sources))
        for name in names
        if name in data
    ]
    return {
        "schema": SCHEMA_WORK_ORDER_PAGE,
        "contract_version": CONTRACT_VERSION,
        **envelope,
        "page_size": size,
        "items": items,
        "next_cursor": next_cursor,
    }


def visible_order(site, name):
    """The stored row of an order the principal may read in ``site``; otherwise 404.

    Unknown, draft, out-of-scope and unreadable orders, and a name differing in case, look
    identical. Also used by the material reads (ADR-0012 M11, M12).
    """
    require_role_read()
    if not isinstance(name, str) or not name or len(name) > ser.MAX_NAME_LENGTH:
        raise frappe.DoesNotExistError(NOT_FOUND_MESSAGE)
    rows = select_orders(site, [["name", "=", name]], limit=1)
    if not rows or rows[0].name != name or not scope.contains(site, rows[0]):
        raise frappe.DoesNotExistError(NOT_FOUND_MESSAGE)
    # Document-level check through Frappe (role, controller hooks); sharing cannot widen it.
    if not frappe.has_permission("Work Order", "read", doc=name, ignore_share_permissions=True):
        raise frappe.DoesNotExistError(NOT_FOUND_MESSAGE)
    row = _fetch([name]).get(name)
    if row is None or not scope.contains(site, row):
        raise frappe.DoesNotExistError(NOT_FOUND_MESSAGE)
    return row


def get_work_order(site, name):
    row = visible_order(site, name)
    zone, envelope = read_context(site)
    sources = _visible_amendment_sources(site, [row])
    work_order = _serialize(name, lambda: _detail(site, row, name, zone, sources))
    return {
        "schema": SCHEMA_WORK_ORDER_DETAIL,
        "contract_version": CONTRACT_VERSION,
        **envelope,
        "work_order": work_order,
    }


def _detail(site, row, name, zone, sources):
    work_order = _summary(row, zone, sources)
    bom = _bom(row.bom_no)
    work_order.update(
        {
            "fingerprint": fp.of_row(row),
            "created_at": ser.erp_timestamp(row.creation, zone),
            "from_wip_warehouse": ser.flag(row.from_wip_warehouse),
            "track_semi_finished_goods": ser.flag(row.track_semi_finished_goods),
            # A BOM's own basis overrides the site default (erpnext get_backflush_based_on).
            "backflush_basis": ser.backflush_basis(
                bom.backflush_based_on or erp_settings.single("backflush_raw_materials_based_on")
            ),
            "bom_process_loss_percentage": ser.exact_decimal(bom.process_loss_percentage),
            "stock_uom_whole_number": _whole_number_unit(row.stock_uom),
            "item_settings": _item_settings(row.production_item),
            "plan_row": _plan_row(site, row) if row.production_plan else None,
            "use_multi_level_bom": ser.flag(row.use_multi_level_bom),
            "skip_transfer": ser.flag(row.skip_transfer),
            "transfer_material_against": ser.transfer_against(row.transfer_material_against),
            "has_serial_no": ser.flag(row.has_serial_no),
            "has_batch_no": ser.flag(row.has_batch_no),
            "operations": _operations(name, zone),
        }
    )
    rows = _required_item_rows(name)
    work_order["required_items"] = [_required_item(row) for row in rows]
    work_order["required_items_version"] = ri.of_rows(rows)
    return work_order


def _bom(bom_no):
    rows = frappe.db.sql(
        """
        select CAST(process_loss_percentage AS CHAR) AS process_loss_percentage, backflush_based_on
        from `tabBOM` where name = %(bom)s
        """,
        {"bom": bom_no},
        as_dict=True,
    )
    if not rows:
        raise ser.ContractValueError("The order's BOM does not exist")
    return rows[0]


def _whole_number_unit(uom):
    if not uom:
        return False
    return ser.flag(frappe.db.get_value("UOM", uom, "must_be_whole_number"))


def _item_settings(item_code):
    rows = frappe.db.sql(
        """
        select has_batch_no, has_serial_no, create_new_batch, has_expiry_date, shelf_life_in_days
        from `tabItem` where name = %(item)s
        """,
        {"item": item_code},
        as_dict=True,
    )
    if not rows:
        raise ser.ContractValueError("The order's production item does not exist")
    item = rows[0]
    shelf_life = item.shelf_life_in_days
    return {
        "has_batch_no": ser.flag(item.has_batch_no),
        "has_serial_no": ser.flag(item.has_serial_no),
        "create_new_batch": ser.flag(item.create_new_batch),
        "has_expiry_date": ser.flag(item.has_expiry_date),
        "shelf_life_in_days": None if shelf_life is None else ser.non_negative_int(shelf_life),
    }


def _plan_row(site, row):
    """Advisory headroom of the order's Production Plan row, computed as ERPNext v16 does.

    ``ProductionPlanWorkOrderQuantities.validate_work_order`` refuses a posting whose committed
    quantity exceeds ``round_up(order_qty * (1 + allowance) - committed by the plan row's other
    submitted orders)``; the same helpers are used here, without their row lock.

    ERPNext counts the row's other orders whatever their Company or warehouses. When the plan
    belongs to another Company, the row names a warehouse outside the caller's site, or another
    draft or submitted order on the row lies outside it, the row's quantities would disclose
    another site's plan or order: they are withheld (null) and only the row's identity is
    reported. They are also withheld unless the confinement check and ERPNext's quantity read
    see one snapshot (:func:`reads_share_one_snapshot`).
    """
    from erpnext.manufacturing.doctype.production_plan.production_plan import (
        round_up_to_whole_unit,
    )
    from erpnext.manufacturing.doctype.production_plan.work_order_quantities import (
        ProductionPlanWorkOrderQuantities,
    )

    invalid = {
        "row_type": None,
        "row": None,
        "planned": None,
        "process_loss_percentage": None,
        "maximum_for_order": "0",
        "remaining": "0",
    }
    references = [f for f in PLAN_ROWS if row.get(f)]
    if len(references) != 1:
        return invalid  # the ERP refuses posting for an order naming no row, or two
    reference_field = references[0]
    row_doctype, qty_field, warehouse_field, row_type = PLAN_ROWS[reference_field]
    reference_name = row.get(reference_field)
    found = frappe.db.sql(
        f"""
        select name, `{qty_field}` AS planned_float, stock_uom, `{warehouse_field}` AS warehouse,
            process_loss_percentage AS loss_float,
            CAST(`{qty_field}` AS CHAR) AS planned,
            CAST(process_loss_percentage AS CHAR) AS process_loss_percentage
        from `tab{row_doctype}` where name = %(row)s and parent = %(plan)s
        """,
        {"row": reference_name, "plan": row.production_plan},
        as_dict=True,
    )
    if not found:
        return invalid
    plan_row = found[0]
    if not (
        reads_share_one_snapshot(_session_settings())
        and _plan_row_confined(site, row, plan_row, reference_field, reference_name)
    ):
        return {
            "row_type": row_type,
            "row": plan_row.name,
            "planned": None,
            "process_loss_percentage": None,
            "maximum_for_order": None,
            "remaining": None,
        }
    quantities = ProductionPlanWorkOrderQuantities(row.production_plan)
    committed = quantities.get_committed_quantities(
        exclude_work_order=row.name,
        reference_field=reference_field,
        reference_name=reference_name,
    )[reference_field].get(reference_name, 0)
    order_qty = quantities.get_order_qty(
        frappe._dict(
            {
                qty_field: frappe.utils.flt(plan_row.planned_float),
                "process_loss_percentage": frappe.utils.flt(plan_row.loss_float),
                "stock_uom": plan_row.stock_uom,
            }
        ),
        reference_field,
    )
    allowance = frappe.utils.flt(
        frappe.db.get_single_value(
            erp_settings.MANUFACTURING_SETTINGS, "overproduction_percentage_for_work_order"
        )
    )
    precision = frappe.get_precision("Work Order", "qty")
    maximum = frappe.utils.flt(
        round_up_to_whole_unit(order_qty * (1 + allowance / 100) - committed, plan_row.stock_uom),
        precision,
    )
    maximum_text = ser.exact_decimal(f"{max(0.0, maximum):.{ser.precision(precision)}f}")
    remaining = max(Decimal(0), Decimal(maximum_text) - Decimal(row.produced_qty))
    return {
        "row_type": row_type,
        "row": plan_row.name,
        "planned": ser.exact_decimal(plan_row.planned),
        "process_loss_percentage": ser.exact_decimal(plan_row.process_loss_percentage),
        "maximum_for_order": maximum_text,
        "remaining": ser.exact_decimal(format(remaining, "f")),
    }


def _session_settings():
    return dict(
        frappe.db.sql(
            "show session variables where Variable_name in "
            "('transaction_isolation', 'tx_isolation', 'autocommit')"
        )
    )


def reads_share_one_snapshot(settings):
    """True when the session's plain reads run in one transaction that keeps one snapshot.

    Frappe runs a request in one transaction (autocommit off) at the server's default isolation,
    REPEATABLE READ on MariaDB, and ERPNext's committed-quantity read is a plain read. On a server
    configured for READ COMMITTED, or with autocommit, an order outside the site could join the
    row between the confinement check and that read. MariaDB 11.1+ names the isolation variable
    ``transaction_isolation``; earlier versions only ``tx_isolation``.
    """
    level = settings.get("transaction_isolation") or settings.get("tx_isolation")
    return settings.get("autocommit") == "OFF" and level in SNAPSHOT_ISOLATION


def _plan_row_confined(site, row, plan_row, reference_field, reference_name):
    """True when nothing outside the caller's site shares the order's plan row.

    ``reference_field`` is a ``PLAN_ROWS`` key, never caller input. A row without a warehouse
    names no site. Cancelled orders are ignored: ERPNext no longer counts them, and their
    quantity is not part of the row's state.
    """
    if plan_row.warehouse and plan_row.warehouse not in site.warehouses:
        return False
    plan_company = frappe.db.sql(
        "select company from `tabProduction Plan` where name = %(plan)s",
        {"plan": row.production_plan},
    )
    if not plan_company or plan_company[0][0] != site.company:
        return False
    others = frappe.db.sql(
        f"""
        select company, fg_warehouse, wip_warehouse from `tabWork Order`
        where production_plan = %(plan)s and `{reference_field}` = %(row)s
            and docstatus < 2 and name != %(name)s
        """,
        {"plan": row.production_plan, "row": reference_name, "name": row.name},
        as_dict=True,
    )
    return all(scope.located_in(site, other) for other in others)


def _required_item_rows(name):
    """The order's required items with each component item's live tracking flags.

    One statement, so the rows and the flags in the version come from one read view.
    """
    rows = frappe.db.sql(
        """
        select required.idx, required.item_code, required.item_name, required.operation,
            required.source_warehouse, required.stock_uom,
            required.include_item_in_manufacturing, required.allow_alternative_item,
            CAST(required.required_qty AS CHAR) AS required_qty,
            CAST(required.transferred_qty AS CHAR) AS transferred_qty,
            CAST(required.consumed_qty AS CHAR) AS consumed_qty,
            CAST(required.returned_qty AS CHAR) AS returned_qty,
            item.name AS item_found, item.has_batch_no, item.has_expiry_date, item.has_serial_no
        from `tabWork Order Item` required
        left join `tabItem` item on item.name = required.item_code
        where required.parent = %(name)s and required.parenttype = 'Work Order'
            and required.parentfield = 'required_items'
        order by required.idx asc
        """,
        {"name": name},
        as_dict=True,
    )
    for row in rows:
        if row.item_found is None:
            raise ser.ContractValueError(f"Required item {row.item_code!r} does not exist")
    return rows


def _required_item(row):
    return {
        "row": int(row.idx),
        "item_code": row.item_code,
        "item_name": ser.optional_text(row.item_name),
        "operation": ser.optional_text(row.operation),
        "source_warehouse": ser.optional_text(row.source_warehouse),
        "stock_uom": ser.optional_text(row.stock_uom),
        "include_item_in_manufacturing": ser.flag(row.include_item_in_manufacturing),
        "allow_alternative_item": ser.flag(row.allow_alternative_item),
        "tracking": {
            "has_batch_no": ser.flag(row.has_batch_no),
            "has_expiry_date": ser.flag(row.has_expiry_date),
            "has_serial_no": ser.flag(row.has_serial_no),
        },
        "quantities": {
            "required": ser.exact_decimal(row.required_qty),
            "transferred": ser.exact_decimal(row.transferred_qty),
            "consumed": ser.exact_decimal(row.consumed_qty),
            "returned": ser.exact_decimal(row.returned_qty),
        },
    }


def _operations(name, zone):
    rows = frappe.db.sql(
        """
        select idx, sequence_id, operation, workstation, workstation_type, bom, status,
            CAST(completed_qty AS CHAR) AS completed_qty,
            CAST(process_loss_qty AS CHAR) AS process_loss_qty,
            CAST(time_in_mins AS CHAR) AS time_in_mins,
            planned_start_time, planned_end_time, actual_start_time, actual_end_time
        from `tabWork Order Operation`
        where parent = %(name)s and parenttype = 'Work Order' and parentfield = 'operations'
        order by idx asc
        """,
        {"name": name},
        as_dict=True,
    )
    return [
        {
            "row": int(row.idx),
            "sequence_id": int(row.sequence_id) if row.sequence_id else None,
            "operation": row.operation,
            "workstation": ser.optional_text(row.workstation),
            "workstation_type": ser.optional_text(row.workstation_type),
            "bom": ser.optional_text(row.bom),
            "status": ser.operation_status(row.status),
            "erp_status": ser.optional_text(row.status),
            "quantities": {
                "completed": ser.exact_decimal(row.completed_qty),
                "process_loss": ser.exact_decimal(row.process_loss_qty),
            },
            "planned_minutes": ser.exact_decimal(row.time_in_mins),
            "planned_start_at": ser.erp_timestamp(row.planned_start_time, zone),
            "planned_end_at": ser.erp_timestamp(row.planned_end_time, zone),
            "actual_start_at": ser.erp_timestamp(row.actual_start_time, zone),
            "actual_end_at": ser.erp_timestamp(row.actual_end_time, zone),
        }
        for row in rows
    ]


def list_deletions(site, cursor=None, deleted_since=None, page_size=None):
    """Deletion markers for Work Orders that were in this site's scope when deleted.

    Frappe records ``delete_doc`` deletions in Deleted Document unless deleted permanently;
    bulk SQL deletion (for example company transaction deletion) is not recorded and old rows can
    be purged, so consumers still run periodic full reconciliation. Restored deletions are still
    reported: Frappe restores a cancelled order as a draft, which is no longer exposed. Frappe can
    reuse a deleted order's name, so a marker applies only to a stored record whose version is not
    newer than ``last_version``. The scan is limited to the site's scope in SQL, so a cursor
    never refers to another Company's or site's deletion.
    """
    require_role_read()
    try:
        size = ser.page_size(page_size)
        if cursor and deleted_since:
            raise ser.ContractValueError("Use either cursor or deleted_since, not both")
        zone, envelope = read_context(site)
        warehouses = tuple(sorted(site.warehouses)) or ("",)
        params = {
            "limit": size + 1,
            "company": site.company,
            "warehouses": warehouses,
            "wip_values": (*warehouses, ""),
        }
        condition = ""
        if cursor:
            position, name = ser.decode_cursor(cursor, CURSOR_DELETIONS, site.site_id)
            params.update(position=position, name=name)
            condition = (
                "and (creation > %(position)s or (creation = %(position)s and name > %(name)s))"
            )
        elif deleted_since:
            params["position"] = ser.parse_since(deleted_since, zone)
            condition = "and creation >= %(position)s"
    except ser.ContractValueError as exc:
        _invalid(exc)

    rows = frappe.db.sql(
        f"""
        select name, creation, deleted_name, data
        from `tabDeleted Document`
        where deleted_doctype = 'Work Order'
            and JSON_VALUE(data, '$.company') = %(company)s
            and JSON_VALUE(data, '$.docstatus') in ('1', '2')
            and JSON_VALUE(data, '$.fg_warehouse') in %(warehouses)s
            and ifnull(JSON_VALUE(data, '$.wip_warehouse'), '') in %(wip_values)s
            {condition}
        order by creation asc, name asc
        limit %(limit)s
        """,
        params,
        as_dict=True,
    )
    scanned = rows[:size]
    next_cursor = None
    if len(rows) > size:
        last = scanned[-1]
        next_cursor = ser.encode_cursor(
            CURSOR_DELETIONS, site.site_id, ser.erp_version(last.creation), last.name
        )
    items = []
    for row in scanned:
        try:
            snapshot = json.loads(row.data or "{}")
        except ValueError:
            continue
        if not isinstance(snapshot, dict) or not scope.contains(site, snapshot):
            continue
        last_version = snapshot.get("modified")
        items.append(
            _serialize(
                row.deleted_name,
                lambda row=row, snapshot=snapshot, last_version=last_version: {
                    "name": row.deleted_name,
                    "deleted_at": ser.erp_timestamp(row.creation, zone),
                    "last_version": ser.erp_version(last_version),
                    "last_lifecycle": ser.lifecycle(snapshot.get("docstatus")),
                },
            )
        )
    return {
        "schema": SCHEMA_WORK_ORDER_DELETION_PAGE,
        "contract_version": CONTRACT_VERSION,
        **envelope,
        "page_size": size,
        "items": items,
        "next_cursor": next_cursor,
    }
