"""ADR-0012 validation probe (measured material inputs) on a disposable ERPNext v16.61.0 site.

Run from the bench's sites directory as the bench user (run.sh does this):
    ../env/bin/python <path>/probe.py <site> <command>
Commands: setup; transfer; measured; consumption; returns; returns_closed; close; batches;
cancel; reads; unanchored.
Prints one JSON object per line. Synthetic data only; never run it against a real site: it
creates a company, items and stock, and changes Stock and Manufacturing Settings. It refuses to
run unless the site's configuration sets ``adr0012_probe_disposable`` (``bench --site <site>
set-config -p adr0012_probe_disposable 1``), and every command but ``setup`` refuses unless the
probe's own company exists.
`setup` needs PROBE_COUNTRY, PROBE_TIME_ZONE and PROBE_CURRENCY (any values ERPNext's setup
wizard accepts, such as a country name, an IANA time zone and a currency code).
"""

import json
import os
import sys
import traceback

import frappe
from frappe.utils import flt, now_datetime

SITE, CMD, ARGS = sys.argv[1], sys.argv[2], sys.argv[3:]
COMPANY = "Probe Works"
ABBR = "PW"
STORES, WIP, FG = f"Stores - {ABBR}", f"Work In Progress - {ABBR}", f"Finished Goods - {ABBR}"


def out(**kv):
    print(json.dumps(kv, default=str), flush=True)


def connect():
    frappe.init(site=SITE, sites_path=".")
    frappe.connect()
    frappe.set_user("Administrator")


def require_disposable_site():
    if not frappe.conf.get("adr0012_probe_disposable"):
        raise SystemExit(
            "refused: this site is not marked disposable (adr0012_probe_disposable is not set)"
        )
    if CMD != "setup" and not frappe.db.exists("Company", COMPANY):
        raise SystemExit(f"refused: {COMPANY} does not exist; run setup on a disposable site first")


def err(e):
    return {"type": type(e).__name__, "msg": frappe.utils.strip_html(str(e))[:300]}


def set_mfg(**values):
    ms = frappe.get_single("Manufacturing Settings")
    ms.update(values)
    ms.flags.ignore_permissions = True
    ms.save()


def default_bom(item):
    return frappe.db.get_value("BOM", {"item": item, "is_default": 1, "docstatus": 1}, "name")


def make_wo(item, qty, skip_transfer=0):
    wo = frappe.get_doc(
        {
            "doctype": "Work Order",
            "production_item": item,
            "bom_no": default_bom(item),
            "qty": qty,
            "company": COMPANY,
            "source_warehouse": STORES,
            "wip_warehouse": WIP,
            "fg_warehouse": FG,
            "skip_transfer": skip_transfer,
            "use_multi_level_bom": 0,
        }
    )
    wo.insert()
    wo.submit()
    return wo.name


def entry(wo, purpose, qty, edit=None, add=None):
    """A stock entry from the order's own maker; edit = {item: qty} on raw-material rows."""
    from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

    se = frappe.get_doc(make_stock_entry(wo, purpose, qty))
    for row in se.items:
        if edit and row.item_code in edit and not row.is_finished_item:
            row.qty = edit[row.item_code]
    for code, qty_, frm, to in add or []:
        se.append("items", {"item_code": code, "qty": qty_, "s_warehouse": frm, "t_warehouse": to})
    se.insert()
    se.submit()
    return se


def rows(se):
    return [
        {
            "item": r.item_code,
            "qty": r.qty,
            "from": r.s_warehouse,
            "to": r.t_warehouse,
            "fg": r.is_finished_item,
            "batch": r.batch_no or None,
        }
        for r in se.items
    ]


def wo_state(wo):
    d = frappe.get_doc("Work Order", wo)
    return {
        "status": d.status,
        "produced": d.produced_qty,
        "transferred_for_mfg": d.material_transferred_for_manufacturing,
        "required": {
            r.item_code: {
                "required": r.required_qty,
                "transferred": r.transferred_qty,
                "consumed": r.consumed_qty,
                "returned": r.get("returned_qty"),
            }
            for r in d.required_items
        },
    }


def wip(item):
    return flt(frappe.db.get_value("Bin", {"item_code": item, "warehouse": WIP}, "actual_qty"))


def attempt(label, fn):
    frappe.db.savepoint("try")
    try:
        result = fn()
        out(case=label, result="ok", **(result or {}))
        return True
    except Exception as e:
        frappe.db.rollback(save_point="try")
        out(case=label, result="refused", error=err(e))
        return False


def setup():
    from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

    if not frappe.db.exists("Company", COMPANY):
        year = now_datetime().year
        setup_complete(
            {
                "currency": os.environ["PROBE_CURRENCY"],
                "full_name": "Probe Admin",
                "company_name": COMPANY,
                "timezone": os.environ["PROBE_TIME_ZONE"],
                "company_abbr": ABBR,
                "industry": "Manufacturing",
                "country": os.environ["PROBE_COUNTRY"],
                "fy_start_date": f"{year}-01-01",
                "fy_end_date": f"{year}-12-31",
                "language": "english",
                "company_tagline": "Probe",
                "email": "probe@example.invalid",
                "password": frappe.generate_hash(length=24),
                "chart_of_accounts": "Standard",
            }
        )
    stock = frappe.get_single("Stock Settings")
    stock.enable_serial_and_batch_no_for_item = 1
    stock.flags.ignore_permissions = True
    stock.save()
    frappe.db.set_value("UOM", "Nos", "must_be_whole_number", 1)
    if not frappe.db.exists("UOM", "Kg"):
        frappe.get_doc({"doctype": "UOM", "uom_name": "Kg"}).insert()
    frappe.db.set_value("UOM", "Kg", "must_be_whole_number", 0)
    group = "Products" if frappe.db.exists("Item Group", "Products") else "All Item Groups"
    items = {
        "RM-1": {"stock_uom": "Kg"},
        "RM-2": {"stock_uom": "Kg"},
        "RM-X": {"stock_uom": "Kg"},
        "RM-B": {
            "stock_uom": "Kg",
            "has_batch_no": 1,
            "has_expiry_date": 1,
            "shelf_life_in_days": 30,
            "create_new_batch": 0,
        },
        "FG-PLAIN": {"stock_uom": "Nos"},
        "FG-PLAIN2": {"stock_uom": "Nos"},
        "FG-BATCH": {
            "stock_uom": "Nos",
            "has_batch_no": 1,
            "has_expiry_date": 1,
            "shelf_life_in_days": 10,
            "create_new_batch": 0,
        },
        "FG-AUTO": {
            "stock_uom": "Nos",
            "has_batch_no": 1,
            "has_expiry_date": 1,
            "shelf_life_in_days": 10,
            "create_new_batch": 1,
            "batch_number_series": "AUTO-.#####",
        },
    }
    for code, extra in items.items():
        if not frappe.db.exists("Item", code):
            frappe.get_doc(
                {
                    "doctype": "Item",
                    "item_code": code,
                    "item_name": code,
                    "item_group": group,
                    "is_stock_item": 1,
                    "include_item_in_manufacturing": 1,
                    "valuation_rate": 10,
                    **extra,
                }
            ).insert()
    if not frappe.db.exists("Item", "FG-B"):
        frappe.get_doc(
            {
                "doctype": "Item",
                "item_code": "FG-B",
                "item_name": "FG-B",
                "item_group": group,
                "is_stock_item": 1,
                "include_item_in_manufacturing": 1,
                "valuation_rate": 10,
                "stock_uom": "Nos",
            }
        ).insert()
    if not default_bom("FG-B"):
        bom = frappe.get_doc(
            {
                "doctype": "BOM",
                "item": "FG-B",
                "company": COMPANY,
                "quantity": 1,
                "is_active": 1,
                "is_default": 1,
                "rm_cost_as_per": "Valuation Rate",
            }
        )
        bom.append("items", {"item_code": "RM-B", "qty": 2, "uom": "Kg", "rate": 10})
        bom.insert()
        bom.submit()
    for fg in ("FG-PLAIN", "FG-PLAIN2", "FG-BATCH", "FG-AUTO"):
        if not default_bom(fg):
            bom = frappe.get_doc(
                {
                    "doctype": "BOM",
                    "item": fg,
                    "company": COMPANY,
                    "quantity": 1,
                    "is_active": 1,
                    "is_default": 1,
                    "rm_cost_as_per": "Valuation Rate",
                }
            )
            bom.append("items", {"item_code": "RM-1", "qty": 2, "uom": "Kg", "rate": 10})
            bom.append("items", {"item_code": "RM-2", "qty": 1, "uom": "Kg", "rate": 10})
            bom.insert()
            bom.submit()
    if not frappe.db.exists("Stock Entry", {"purpose": "Material Receipt", "docstatus": 1}):
        se = frappe.get_doc(
            {"doctype": "Stock Entry", "stock_entry_type": "Material Receipt", "company": COMPANY}
        )
        for code in ("RM-1", "RM-2", "RM-X"):
            se.append(
                "items", {"item_code": code, "qty": 10000, "t_warehouse": STORES, "basic_rate": 10}
            )
        se.insert()
        se.submit()
        from frappe.utils import add_days, nowdate

        for code, days in (("RMB-OLD", 5), ("RMB-NEW", 25)):
            frappe.get_doc(
                {
                    "doctype": "Batch",
                    "batch_id": code,
                    "item": "RM-B",
                    "manufacturing_date": add_days(nowdate(), days - 30),
                    "expiry_date": add_days(nowdate(), days),
                }
            ).insert()
            r = frappe.get_doc(
                {
                    "doctype": "Stock Entry",
                    "stock_entry_type": "Material Receipt",
                    "company": COMPANY,
                }
            )
            r.append(
                "items",
                {
                    "item_code": "RM-B",
                    "qty": 100,
                    "t_warehouse": STORES,
                    "basic_rate": 10,
                    "use_serial_batch_fields": 1,
                    "batch_no": code,
                },
            )
            r.insert()
            r.submit()
    set_mfg(
        overproduction_percentage_for_work_order=10,
        backflush_raw_materials_based_on="BOM",
        make_serial_no_batch_from_work_order=0,
        material_consumption=0,
        transfer_extra_materials_percentage=0,
        validate_components_quantities_per_bom=0,
    )
    frappe.db.commit()
    out(
        setup="done",
        versions={a: frappe.get_attr(f"{a}.__version__") for a in ("frappe", "erpnext")},
        db_version=frappe.db.sql("select version()")[0][0],
        snapshot_isolation=frappe.db.sql("select @@innodb_snapshot_isolation")[0][0]
        if frappe.db.sql("show variables like 'innodb_snapshot_isolation'")
        else None,
        time_zone=frappe.db.get_single_value("System Settings", "time_zone"),
    )


# ------------------------------------------------------------------------------------ scenarios

BASES = ("BOM", "Material Transferred for Manufacture")


def transfer():
    """Transfers to WIP: partial, over the order's need, an item outside the BOM, an order that
    skips transfer, and the extra-transfer allowance."""
    for basis in BASES:
        set_mfg(backflush_raw_materials_based_on=basis, transfer_extra_materials_percentage=0)
        wo = make_wo("FG-PLAIN", 10)
        attempt(
            f"[{basis}] partial transfer for 4 of 10",
            lambda: {
                "rows": rows(entry(wo, "Material Transfer for Manufacture", 4)),
                "order": wo_state(wo),
            },
        )
        attempt(
            f"[{basis}] measured transfer: RM-1 9.5 for the next 4 (BOM 8)",
            lambda: {
                "rows": rows(entry(wo, "Material Transfer for Manufacture", 4, edit={"RM-1": 9.5})),
                "order": wo_state(wo),
            },
        )
        attempt(
            f"[{basis}] transfer RM-1 30 more (the order needs 20 in all)",
            lambda: {
                "rows": rows(entry(wo, "Material Transfer for Manufacture", 2, edit={"RM-1": 30})),
                "order": wo_state(wo),
            },
        )
        attempt(
            f"[{basis}] transfer including RM-X, outside the BOM",
            lambda: {
                "rows": rows(
                    entry(
                        wo, "Material Transfer for Manufacture", 1, add=[("RM-X", 1, STORES, WIP)]
                    )
                ),
                "order": wo_state(wo),
            },
        )
        skip = make_wo("FG-PLAIN", 10, skip_transfer=1)
        attempt(
            f"[{basis}] transfer for an order that skips transfer",
            lambda: {
                "rows": rows(entry(skip, "Material Transfer for Manufacture", 2)),
                "order": wo_state(skip),
            },
        )
        set_mfg(transfer_extra_materials_percentage=10)
        wo2 = make_wo("FG-PLAIN", 10)
        attempt(
            f"[{basis}] allowance 10%: transfer for 11 of 10",
            lambda: {
                "rows": rows(entry(wo2, "Material Transfer for Manufacture", 11)),
                "order": wo_state(wo2),
            },
        )
        attempt(
            f"[{basis}] allowance 10%: then 1 more (12 of 10)",
            lambda: {
                "rows": rows(entry(wo2, "Material Transfer for Manufacture", 1)),
                "order": wo_state(wo2),
            },
        )
        set_mfg(transfer_extra_materials_percentage=0)
    frappe.db.commit()


def measured():
    """Manufacture entries whose raw-material rows carry measured quantities."""
    for basis in BASES:
        for check in (0, 1):
            set_mfg(
                backflush_raw_materials_based_on=basis, validate_components_quantities_per_bom=check
            )
            wo = make_wo("FG-PLAIN", 10)
            entry(wo, "Material Transfer for Manufacture", 10)
            tag = f"[{basis}, per-BOM check {check}]"
            before = {"RM-1": wip("RM-1"), "RM-2": wip("RM-2")}
            attempt(
                f"{tag} manufacture 5, as proposed",
                lambda: {"rows": rows(entry(wo, "Manufacture", 5)), "order": wo_state(wo)},
            )
            attempt(
                f"{tag} manufacture 2 with RM-1 measured 3.5 (BOM 4)",
                lambda: {
                    "rows": rows(entry(wo, "Manufacture", 2, edit={"RM-1": 3.5})),
                    "order": wo_state(wo),
                },
            )
            attempt(
                f"{tag} manufacture 1 with RM-1 measured 2.5 (BOM 2)",
                lambda: {
                    "rows": rows(entry(wo, "Manufacture", 1, edit={"RM-1": 2.5})),
                    "order": wo_state(wo),
                },
            )
            attempt(
                f"{tag} manufacture 1 with RM-1 measured 50 (more than the order received)",
                lambda: {
                    "rows": rows(entry(wo, "Manufacture", 1, edit={"RM-1": 50})),
                    "order": wo_state(wo),
                },
            )
            out(case=f"{tag} WIP", before=before, after={"RM-1": wip("RM-1"), "RM-2": wip("RM-2")})
    set_mfg(backflush_raw_materials_based_on="BOM", validate_components_quantities_per_bom=0)
    frappe.db.commit()


def consumption():
    """Material Consumption for Manufacture entries before the Manufacture entry."""
    for basis in BASES:
        set_mfg(backflush_raw_materials_based_on=basis, material_consumption=0)
        wo = make_wo("FG-PLAIN", 10)
        entry(wo, "Material Transfer for Manufacture", 10)
        attempt(
            f"[{basis}] consumption entry with the setting off",
            lambda: {
                "rows": rows(entry(wo, "Material Consumption for Manufacture", 5)),
                "order": wo_state(wo),
            },
        )
        set_mfg(material_consumption=1)
        attempt(
            f"[{basis}] consumption entry for 5, RM-1 measured 9 (BOM 10)",
            lambda: {
                "rows": rows(
                    entry(wo, "Material Consumption for Manufacture", 5, edit={"RM-1": 9})
                ),
                "order": wo_state(wo),
            },
        )
        attempt(
            f"[{basis}] then manufacture 5: which raw materials does it add?",
            lambda: {"rows": rows(entry(wo, "Manufacture", 5)), "order": wo_state(wo)},
        )
        attempt(
            f"[{basis}] then manufacture 5 more (raw materials left in WIP?)",
            lambda: {
                "rows": rows(entry(wo, "Manufacture", 5)),
                "order": wo_state(wo),
                "wip": {"RM-1": wip("RM-1"), "RM-2": wip("RM-2")},
            },
        )
        set_mfg(material_consumption=0)
    set_mfg(backflush_raw_materials_based_on="BOM")
    frappe.db.commit()


def returns():
    """Returning what is left in WIP to the source warehouse."""
    from erpnext.manufacturing.doctype.work_order.work_order import make_stock_return_entry

    for basis in BASES:
        set_mfg(backflush_raw_materials_based_on=basis)
        wo = make_wo("FG-PLAIN", 10)
        entry(wo, "Material Transfer for Manufacture", 10)
        entry(wo, "Manufacture", 6, edit={"RM-1": 11})

        def ret():
            se = make_stock_return_entry(wo)
            if not se:
                return {"return": None, "order": wo_state(wo)}
            se.insert()
            se.submit()
            return {
                "purpose": se.purpose,
                "is_return": se.is_return,
                "rows": rows(se),
                "order": wo_state(wo),
                "wip": {"RM-1": wip("RM-1"), "RM-2": wip("RM-2")},
            }

        attempt(f"[{basis}] return after manufacturing 6 of 10 (RM-1 measured 11)", ret)
        attempt(
            f"[{basis}] manufacture 1 after the return",
            lambda: {"rows": rows(entry(wo, "Manufacture", 1)), "order": wo_state(wo)},
        )
    set_mfg(backflush_raw_materials_based_on="BOM")
    frappe.db.commit()


def close():
    """Closing or stopping an order with material left in WIP, and transfers afterwards."""
    from erpnext.manufacturing.doctype.work_order.work_order import close_work_order, stop_unstop

    wo = make_wo("FG-PLAIN", 10)
    entry(wo, "Material Transfer for Manufacture", 10)
    entry(wo, "Manufacture", 4)
    attempt(
        "stop with material in WIP",
        lambda: {"status": stop_unstop(wo, "Stopped"), "order": wo_state(wo)},
    )
    attempt(
        "transfer to a stopped order",
        lambda: {"rows": rows(entry(wo, "Material Transfer for Manufacture", 1))},
    )
    attempt("manufacture on a stopped order", lambda: {"rows": rows(entry(wo, "Manufacture", 1))})
    attempt("unstop", lambda: {"status": stop_unstop(wo, "Resumed"), "order": wo_state(wo)})
    attempt(
        "close with material in WIP",
        lambda: {
            "status": close_work_order(wo, "Closed"),
            "order": wo_state(wo),
            "wip": {"RM-1": wip("RM-1"), "RM-2": wip("RM-2")},
        },
    )
    attempt(
        "transfer to a closed order",
        lambda: {"rows": rows(entry(wo, "Material Transfer for Manufacture", 1))},
    )
    frappe.db.commit()


def batches():
    """A batch-tracked raw material: transfer of a chosen batch, consumption from WIP."""
    set_mfg(backflush_raw_materials_based_on="Material Transferred for Manufacture")
    from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

    wo = make_wo("FG-B", 10)

    def transfer_new():
        se = frappe.get_doc(make_stock_entry(wo, "Material Transfer for Manufacture", 5))
        for r in se.items:
            r.use_serial_batch_fields = 1
            r.batch_no = "RMB-NEW"
        se.insert()
        se.submit()
        return {"rows": rows(se), "order": wo_state(wo)}

    attempt("transfer RM-B for 5, batch RMB-NEW chosen (RMB-OLD expires first)", transfer_new)

    def transfer_default():
        se = frappe.get_doc(make_stock_entry(wo, "Material Transfer for Manufacture", 5))
        proposed = [
            (r.item_code, r.batch_no or None, r.get("serial_and_batch_bundle")) for r in se.items
        ]
        se.insert()
        se.submit()
        bundles = [
            frappe.get_all(
                "Serial and Batch Entry", {"parent": r.serial_and_batch_bundle}, ["batch_no", "qty"]
            )
            for r in se.items
            if r.serial_and_batch_bundle
        ]
        return {"proposed": proposed, "rows": rows(se), "bundles": bundles}

    attempt("transfer RM-B for 5, no batch given", transfer_default)

    def manufacture():
        se = frappe.get_doc(make_stock_entry(wo, "Manufacture", 4))
        proposed = [(r.item_code, r.batch_no or None, r.qty) for r in se.items]
        se.insert()
        se.submit()
        bundles = [
            frappe.get_all(
                "Serial and Batch Entry", {"parent": r.serial_and_batch_bundle}, ["batch_no", "qty"]
            )
            for r in se.items
            if r.serial_and_batch_bundle
        ]
        return {"proposed": proposed, "rows": rows(se), "bundles": bundles}

    attempt("manufacture 4: which RM-B batches are consumed", manufacture)

    def manufacture_batch(batch, qty):
        se = frappe.get_doc(make_stock_entry(wo, "Manufacture", 1))
        for r in se.items:
            if r.item_code == "RM-B":
                r.use_serial_batch_fields = 1
                r.batch_no = batch
                r.qty = qty
                r.serial_and_batch_bundle = None
        se.insert()
        se.submit()
        return {"rows": rows(se), "order": wo_state(wo)}

    attempt(
        "manufacture 1 consuming 2.2 of RMB-NEW, measured",
        lambda: manufacture_batch("RMB-NEW", 2.2),
    )
    attempt(
        "manufacture 1 consuming a batch never transferred (RMB-NONE)",
        lambda: manufacture_batch("RMB-NONE", 2),
    )
    out(
        case="RM-B in WIP by batch",
        batches=frappe.db.sql(
            """select b.batch_no, sum(b.qty) from `tabSerial and Batch Entry` b
           join `tabSerial and Batch Bundle` h on h.name = b.parent
           where h.item_code='RM-B' and h.warehouse=%s and h.is_cancelled=0 and h.docstatus=1
           group by b.batch_no""",
            WIP,
        ),
    )
    set_mfg(backflush_raw_materials_based_on="BOM")
    frappe.db.commit()


def cancel():
    """Cancelling a transfer after its material was consumed, and in the right order."""
    set_mfg(backflush_raw_materials_based_on="Material Transferred for Manufacture")
    wo = make_wo("FG-PLAIN", 10)
    t = entry(wo, "Material Transfer for Manufacture", 10)
    m = entry(wo, "Manufacture", 10)
    attempt(
        "cancel the transfer while its material is consumed",
        lambda: (frappe.get_doc("Stock Entry", t.name).cancel(), {"order": wo_state(wo)})[1],
    )
    attempt(
        "cancel the manufacture entry",
        lambda: (frappe.get_doc("Stock Entry", m.name).cancel(), {"order": wo_state(wo)})[1],
    )
    attempt(
        "then cancel the transfer",
        lambda: (frappe.get_doc("Stock Entry", t.name).cancel(), {"order": wo_state(wo)})[1],
    )
    set_mfg(backflush_raw_materials_based_on="BOM")
    frappe.db.commit()


def reads():
    """An order's stock entries by purpose, as a per-order read would list them."""
    wo = frappe.get_all(
        "Work Order",
        {"docstatus": 1, "production_item": "FG-PLAIN"},
        pluck="name",
        order_by="creation desc",
        limit=1,
    )[0]
    entries = frappe.get_all(
        "Stock Entry",
        filters={"work_order": wo},
        fields=[
            "name",
            "purpose",
            "stock_entry_type",
            "is_return",
            "docstatus",
            "posting_date",
            "posting_time",
            "fg_completed_qty",
            "amended_from",
        ],
        order_by="creation",
    )
    out(
        case="per-order entries",
        work_order=wo,
        entries=entries,
        fields_on_stock_entry=sorted(
            f.fieldname
            for f in frappe.get_meta("Stock Entry").fields
            if f.fieldname
            in ("work_order", "job_card", "is_return", "process_loss_qty", "fg_completed_qty")
        ),
    )


def returns_closed():
    """Returning what is left in WIP once the order is closed or completed."""
    from erpnext.manufacturing.doctype.work_order.work_order import (
        close_work_order,
        make_stock_return_entry,
    )

    set_mfg(backflush_raw_materials_based_on="Material Transferred for Manufacture")
    for how in ("closed", "completed"):
        wo = make_wo("FG-PLAIN", 10)
        entry(wo, "Material Transfer for Manufacture", 10, edit={"RM-1": 24})
        if how == "closed":
            entry(wo, "Manufacture", 6, edit={"RM-1": 11})
            close_work_order(wo, "Closed")
        else:
            entry(wo, "Manufacture", 10, edit={"RM-1": 19})

        out(case=f"before the return ({how})", order=wo_state(wo))

        def ret():
            se = make_stock_return_entry(wo)
            if not se:
                return {"return": None, "order": wo_state(wo)}
            proposed = rows(se)
            se.insert()
            se.submit()
            return {
                "purpose": se.purpose,
                "is_return": se.is_return,
                "proposed": proposed,
                "rows": rows(se),
                "order": wo_state(wo),
            }

        attempt(f"return after the order is {how} (RM-1 24 transferred)", ret)
        attempt(f"a second return after the order is {how}", ret)
    set_mfg(backflush_raw_materials_based_on="BOM")
    frappe.db.commit()


def unanchored():
    """Measured transfers without a For Quantity, a mid-run return and late consumption."""
    for basis in BASES:
        set_mfg(backflush_raw_materials_based_on=basis, material_consumption=0)
        wo = make_wo("FG-PLAIN", 10)

        def transfer(lines):
            se = frappe.get_doc(
                {
                    "doctype": "Stock Entry",
                    "company": COMPANY,
                    "work_order": wo,
                    "stock_entry_type": "Material Transfer for Manufacture",
                    "fg_completed_qty": 0,
                    "items": [
                        {"item_code": code, "qty": qty, "s_warehouse": STORES, "t_warehouse": WIP}
                        for code, qty in lines
                    ],
                }
            )
            se.insert()
            se.submit()
            return {
                "rows": rows(se),
                "fg_completed_qty": se.fg_completed_qty,
                "order": wo_state(wo),
            }

        attempt(
            f"[{basis}] measured transfer, no For Quantity: RM-1 9.5, RM-2 4",
            lambda: transfer([("RM-1", 9.5), ("RM-2", 4)]),
        )
        attempt(
            f"[{basis}] then manufacture 4 with measured RM-1 8.2",
            lambda: {
                "rows": rows(entry(wo, "Manufacture", 4, edit={"RM-1": 8.2})),
                "order": wo_state(wo),
            },
        )
        attempt(
            f"[{basis}] measured transfer, no For Quantity: RM-1 30 (20 required)",
            lambda: transfer([("RM-1", 30)]),
        )
        attempt(
            f"[{basis}] then manufacture 6 with measured rows (RM-2 short)",
            lambda: {
                "rows": rows(entry(wo, "Manufacture", 6, edit={"RM-1": 12.4})),
                "order": wo_state(wo),
            },
        )
        attempt(
            f"[{basis}] consumption entry with no output pending",
            lambda: {
                "rows": rows(
                    frappe.get_doc(make_consumption(wo)).insert().submit()
                    or frappe.get_last_doc("Stock Entry")
                ),
                "order": wo_state(wo),
            },
        )
        attempt(
            f"[{basis}] measured transfer of the rest: RM-1 10.5, RM-2 6",
            lambda: transfer([("RM-1", 10.5), ("RM-2", 6)]),
        )
        attempt(
            f"[{basis}] then manufacture 6 with measured rows",
            lambda: {
                "rows": rows(entry(wo, "Manufacture", 6, edit={"RM-1": 12.4})),
                "order": wo_state(wo),
            },
        )

        def back():
            se = frappe.get_doc(
                {
                    "doctype": "Stock Entry",
                    "company": COMPANY,
                    "work_order": wo,
                    "stock_entry_type": "Material Transfer",
                    "items": [
                        {"item_code": "RM-1", "qty": 1, "s_warehouse": WIP, "t_warehouse": STORES}
                    ],
                }
            )
            se.insert()
            se.submit()
            return {"work_order_kept": se.work_order, "order": wo_state(wo)}

        attempt(f"[{basis}] plain Material Transfer back to stores naming the order", back)

        def late():
            se = frappe.get_doc(make_consumption(wo))
            se.insert()
            se.submit()
            return {"rows": rows(se), "order": wo_state(wo)}

        attempt(f"[{basis}] consumption entry after the order is completed", late)
    set_mfg(backflush_raw_materials_based_on="BOM")
    frappe.db.commit()


def make_consumption(wo):
    from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

    se = make_stock_entry(wo, "Material Consumption for Manufacture", 1)
    se = frappe.get_doc(se)
    se.items = [r for r in se.items if not r.is_finished_item]
    if not se.items:
        se.append("items", {"item_code": "RM-1", "qty": 0.5, "s_warehouse": WIP})
    return se.as_dict()


COMMANDS = {
    "returns_closed": returns_closed,
    "unanchored": unanchored,
    "setup": setup,
    "transfer": transfer,
    "measured": measured,
    "consumption": consumption,
    "returns": returns,
    "close": close,
    "batches": batches,
    "cancel": cancel,
    "reads": reads,
}

if __name__ == "__main__":
    connect()
    try:
        require_disposable_site()
        COMMANDS[CMD]()
    except Exception:
        out(fatal=traceback.format_exc()[-1500:])
        raise
    finally:
        frappe.destroy()
