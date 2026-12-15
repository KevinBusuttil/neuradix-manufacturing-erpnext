"""ADR-0012 validation probe (measured material inputs) on a disposable ERPNext v16.61.0 site.

Run from the bench's sites directory as the bench user (run.sh does this):
    ../env/bin/python <path>/probe.py <site> <command>
Commands: setup; transfer; measured; consumption; returns; returns_closed; close; batches;
cancel; reads; unanchored; sweep; leftovers; valuation; rights.
Prints one JSON object per line. Synthetic data only; never run it against a real site: it
creates a company, items and stock, and changes Stock and Manufacturing Settings. It refuses to
run unless the site's own ``site_config.json`` sets ``adr0012_probe_disposable`` (``bench --site
<site> set-config -p adr0012_probe_disposable 1``), and refuses if the bench-wide
``common_site_config.json`` sets it, which would mark every site on the bench. Every command but
``setup`` refuses unless the probe's own company exists.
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


FLAG = "adr0012_probe_disposable"


def require_disposable_site():
    # frappe.conf merges the bench-wide config into the site's, so read the site's own file.
    common = os.path.join(frappe.local.sites_path, "common_site_config.json")
    if os.path.exists(common) and frappe.get_file_json(common).get(FLAG):
        raise SystemExit(f"refused: {FLAG} is set bench-wide; set it on the disposable site only")
    if not frappe.get_file_json(frappe.get_site_path("site_config.json")).get(FLAG):
        raise SystemExit(f"refused: this site is not marked disposable ({FLAG} is not set)")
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


def new_wip():
    """A work-in-progress warehouse that only the next order uses."""
    n = frappe.db.count("Warehouse", {"warehouse_name": ["like", "WIP probe %"]}) + 1
    return (
        frappe.get_doc(
            {
                "doctype": "Warehouse",
                "warehouse_name": f"WIP probe {n}",
                "company": COMPANY,
                "parent_warehouse": frappe.db.get_value("Warehouse", WIP, "parent_warehouse"),
            }
        )
        .insert()
        .name
    )


def make_wo(item, qty, skip_transfer=0, wip_warehouse=WIP):
    wo = frappe.get_doc(
        {
            "doctype": "Work Order",
            "production_item": item,
            "bom_no": default_bom(item),
            "qty": qty,
            "company": COMPANY,
            "source_warehouse": STORES,
            "wip_warehouse": wip_warehouse,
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


def forced_transfer(wo, qty):
    """A transfer for `qty` with the BOM's rows, written out when the maker proposes none."""
    from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

    se = frappe.get_doc(make_stock_entry(wo, "Material Transfer for Manufacture", qty))
    if not se.items:
        to = frappe.db.get_value("Work Order", wo, "wip_warehouse")
        for code, per_unit in (("RM-1", 2), ("RM-2", 1)):
            se.append(
                "items",
                {
                    "item_code": code,
                    "qty": per_unit * qty,
                    "s_warehouse": STORES,
                    "t_warehouse": to,
                },
            )
    se.insert()
    se.submit()
    return se


def free_transfer(wo, lines, source=STORES, target=None):
    """A transfer naming the order, with explicit rows and no For Quantity."""
    target = target or frappe.db.get_value("Work Order", wo, "wip_warehouse")
    se = frappe.get_doc(
        {
            "doctype": "Stock Entry",
            "company": COMPANY,
            "work_order": wo,
            "stock_entry_type": "Material Transfer for Manufacture",
            "fg_completed_qty": 0,
            "items": [
                {"item_code": c, "qty": q, "s_warehouse": source, "t_warehouse": target}
                for c, q in lines
            ],
        }
    )
    se.insert()
    se.submit()
    return se


def plain_back(wo, qty):
    """A plain Material Transfer from the order's WIP back to stores that names the order."""
    se = frappe.get_doc(
        {
            "doctype": "Stock Entry",
            "company": COMPANY,
            "work_order": wo,
            "stock_entry_type": "Material Transfer",
            "items": [
                {
                    "item_code": "RM-1",
                    "qty": qty,
                    "s_warehouse": frappe.db.get_value("Work Order", wo, "wip_warehouse"),
                    "t_warehouse": STORES,
                }
            ],
        }
    )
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


def wip(item, warehouse=WIP):
    return flt(
        frappe.db.get_value("Bin", {"item_code": item, "warehouse": warehouse}, "actual_qty")
    )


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
    mark = "adr0012 probe setup receipt"
    if not frappe.db.exists("Stock Entry", {"remarks": mark, "docstatus": 1}):
        se = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "stock_entry_type": "Material Receipt",
                "company": COMPANY,
                "remarks": mark,
            }
        )
        for code in ("RM-1", "RM-2", "RM-X"):
            se.append(
                "items", {"item_code": code, "qty": 10000, "t_warehouse": STORES, "basic_rate": 10}
            )
        se.insert()
        se.submit()
    from frappe.utils import add_days, nowdate

    for code, days in (("RMB-OLD", 5), ("RMB-NEW", 25)):
        if not frappe.db.exists("Batch", code):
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
        # Over-production allowance 10 % throughout; extra transfer 0 %, then 20 %.
        for extra, first in ((0, 11), (20, 12)):
            set_mfg(transfer_extra_materials_percentage=extra)
            wo2 = make_wo("FG-PLAIN", 10)
            attempt(
                f"[{basis}] extra transfer {extra}%: transfer for {first} of 10",
                lambda: {"rows": rows(forced_transfer(wo2, first)), "order": wo_state(wo2)},
            )
            attempt(
                f"[{basis}] extra transfer {extra}%: then 1 more ({first + 1} of 10)",
                lambda: {"rows": rows(forced_transfer(wo2, 1)), "order": wo_state(wo2)},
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
    """Stopping or closing an order part-way, with material in WIP: what still posts."""
    from erpnext.manufacturing.doctype.work_order.work_order import (
        close_work_order,
        make_stock_return_entry,
        stop_unstop,
    )

    set_mfg(backflush_raw_materials_based_on="BOM", material_consumption=0)
    wo = make_wo("FG-PLAIN", 10)
    entry(wo, "Material Transfer for Manufacture", 6)
    entry(wo, "Manufacture", 4)
    attempt(
        "in process: plain transfer of RM-1 1 back to stores naming the order",
        lambda: {"work_order_kept": plain_back(wo, 1).work_order, "order": wo_state(wo)},
    )

    def ret():
        se = make_stock_return_entry(wo)
        if not se:
            return {"return": None}
        se.insert()
        se.submit()
        return {"rows": rows(se), "order": wo_state(wo)}

    def forward_entries(state):
        attempt(
            f"{state}: transfer for 1 (the maker's rows)",
            lambda: {"rows": rows(forced_transfer(wo, 1))},
        )
        attempt(
            f"{state}: transfer with explicit rows, no For Quantity",
            lambda: {"rows": rows(free_transfer(wo, [("RM-1", 1)]))},
        )
        attempt(f"{state}: manufacture 1", lambda: {"rows": rows(entry(wo, "Manufacture", 1))})
        attempt(
            f"{state}: consumption entry",
            lambda: {
                "rows": rows(
                    frappe.get_doc(make_consumption(wo)).insert().submit()
                    or frappe.get_last_doc("Stock Entry")
                )
            },
        )
        attempt(
            f"{state}: plain transfer of RM-1 1 back to stores naming the order",
            lambda: {"work_order_kept": plain_back(wo, 1).work_order},
        )

    attempt(
        "stop with material in WIP",
        lambda: {"status": stop_unstop(wo, "Stopped"), "order": wo_state(wo)},
    )
    forward_entries("stopped")
    attempt("stopped: the order's return", ret)
    attempt("unstop", lambda: {"status": stop_unstop(wo, "Resumed"), "order": wo_state(wo)})
    attempt(
        "close with material in WIP",
        lambda: {
            "status": close_work_order(wo, "Closed"),
            "order": wo_state(wo),
            "wip": {"RM-1": wip("RM-1"), "RM-2": wip("RM-2")},
        },
    )
    forward_entries("closed")
    attempt("closed: the order's return", ret)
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

    def cancel_case(label, se, wo):
        attempt(
            label,
            lambda: (frappe.get_doc("Stock Entry", se.name).cancel(), {"order": wo_state(wo)})[1],
        )

    # 1. The shared WIP, which holds other orders' material.
    wo = make_wo("FG-PLAIN", 10)
    t = entry(wo, "Material Transfer for Manufacture", 10)
    entry(wo, "Manufacture", 10)
    out(case="shared WIP before the cancel", wip={"RM-1": wip("RM-1"), "RM-2": wip("RM-2")})
    cancel_case("shared WIP: cancel the transfer while its material is consumed", t, wo)

    # 2. A WIP that only this order uses.
    own = new_wip()
    wo = make_wo("FG-PLAIN", 10, wip_warehouse=own)
    t = entry(wo, "Material Transfer for Manufacture", 10)
    m = entry(wo, "Manufacture", 10)
    out(case="own WIP before the cancel", wip={"RM-1": wip("RM-1", own), "RM-2": wip("RM-2", own)})
    cancel_case("own WIP: cancel the transfer while its material is consumed", t, wo)
    cancel_case("own WIP: cancel the manufacture entry first", m, wo)
    cancel_case("own WIP: then cancel the transfer", t, wo)
    set_mfg(backflush_raw_materials_based_on="BOM")
    frappe.db.commit()


def reads():
    """An order's stock entries by purpose, as a per-order read would list them."""
    from erpnext.manufacturing.doctype.work_order.work_order import make_stock_return_entry

    set_mfg(backflush_raw_materials_based_on="Material Transferred for Manufacture")
    wo = make_wo("FG-PLAIN", 10)
    entry(wo, "Material Transfer for Manufacture", 10, edit={"RM-1": 21})
    entry(wo, "Manufacture", 10, edit={"RM-1": 20})
    ret = make_stock_return_entry(wo)
    ret.insert()
    ret.submit()
    set_mfg(backflush_raw_materials_based_on="BOM")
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
    frappe.db.commit()


def returns_closed():
    """Returning what is left in WIP once the order is closed or completed."""
    from erpnext.manufacturing.doctype.work_order.work_order import (
        close_work_order,
        make_stock_return_entry,
    )

    for basis, how in ((b, h) for b in BASES for h in ("closed", "completed")):
        set_mfg(backflush_raw_materials_based_on=basis)
        wo = make_wo("FG-PLAIN", 10)
        entry(wo, "Material Transfer for Manufacture", 10, edit={"RM-1": 24})
        if how == "closed":
            entry(wo, "Manufacture", 6, edit={"RM-1": 11})
            close_work_order(wo, "Closed")
        else:
            entry(wo, "Manufacture", 10, edit={"RM-1": 19})

        out(case=f"[{basis}] before the return ({how})", order=wo_state(wo))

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

        attempt(f"[{basis}] return after the order is {how} (RM-1 24 transferred)", ret)
        attempt(f"[{basis}] a second return after the order is {how}", ret)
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


def sweep():
    """Surplus of a component nobody measures: what the final output consumes, what is left."""
    set_mfg(transfer_extra_materials_percentage=20, material_consumption=0)
    for basis in BASES:
        set_mfg(backflush_raw_materials_based_on=basis)
        own = new_wip()
        wo = make_wo("FG-PLAIN", 10, wip_warehouse=own)
        attempt(
            f"[{basis}] transfer RM-1 20 and RM-2 12 (BOM 10; extra transfer 20 %)",
            lambda: {"rows": rows(free_transfer(wo, [("RM-1", 20), ("RM-2", 12)]))},
        )
        attempt(
            f"[{basis}] manufacture 6, as proposed",
            lambda: {"rows": rows(entry(wo, "Manufacture", 6)), "order": wo_state(wo)},
        )

        def consumption_without_quantity():
            se = frappe.get_doc(make_consumption(wo))
            se.fg_completed_qty = 0
            se.insert()
            se.submit()
            return {"rows": rows(se)}

        attempt(f"[{basis}] consumption entry with For Quantity 0", consumption_without_quantity)
        attempt(
            f"[{basis}] manufacture the last 4, as proposed",
            lambda: {
                "rows": rows(entry(wo, "Manufacture", 4)),
                "order": wo_state(wo),
                "left_in_wip": {"RM-1": wip("RM-1", own), "RM-2": wip("RM-2", own)},
            },
        )
    set_mfg(backflush_raw_materials_based_on="BOM", transfer_extra_materials_percentage=0)
    frappe.db.commit()


def leftovers():
    """What is left in an order's own WIP: its return after a plain transfer back, and a lot that
    expired while in WIP (its expiry date is moved to yesterday after the transfer, standing in
    for time passing)."""
    from erpnext.manufacturing.doctype.work_order.work_order import (
        close_work_order,
        make_stock_return_entry,
    )
    from frappe.utils import add_days, nowdate

    set_mfg(backflush_raw_materials_based_on="BOM", material_consumption=0)
    own = new_wip()
    wo = make_wo("FG-PLAIN", 10, wip_warehouse=own)
    entry(wo, "Material Transfer for Manufacture", 6)
    entry(wo, "Manufacture", 4)
    attempt(
        "plain transfer of RM-1 2 back to stores naming the order (own WIP)",
        lambda: {
            "rows": rows(plain_back(wo, 2)),
            "order": wo_state(wo),
            "left_in_wip": {"RM-1": wip("RM-1", own), "RM-2": wip("RM-2", own)},
        },
    )
    close_work_order(wo, "Closed")

    def ret(explicit=None):
        se = make_stock_return_entry(wo)
        proposed = rows(se)
        for r in se.items:
            if explicit and r.item_code in explicit:
                r.qty = explicit[r.item_code]
        se.insert()
        se.submit()
        return {"proposed": proposed, "rows": rows(se), "order": wo_state(wo)}

    attempt("closed: the order's return as proposed (own WIP)", ret)
    attempt(
        "closed: the order's return with what is left (RM-1 2, RM-2 2)",
        lambda: ret({"RM-1": 2, "RM-2": 2}),
    )

    own_b = new_wip()
    wo_b = make_wo("FG-B", 10, wip_warehouse=own_b)
    code = f"RMB-EXP-{frappe.db.count('Batch', {'batch_id': ['like', 'RMB-EXP-%']}) + 1}"
    frappe.get_doc(
        {
            "doctype": "Batch",
            "batch_id": code,
            "item": "RM-B",
            "manufacturing_date": add_days(nowdate(), -20),
            "expiry_date": add_days(nowdate(), 10),
        }
    ).insert()

    def stock_entry(purpose, frm, to, qty, **header):
        se = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "company": COMPANY,
                "stock_entry_type": purpose,
                **header,
                "items": [
                    {
                        "item_code": "RM-B",
                        "qty": qty,
                        "s_warehouse": frm,
                        "t_warehouse": to,
                        "basic_rate": 10,
                        "use_serial_batch_fields": 1,
                        "batch_no": code,
                    }
                ],
            }
        )
        se.insert()
        se.submit()
        return se

    stock_entry("Material Receipt", None, STORES, 10)
    stock_entry(
        "Material Transfer for Manufacture", STORES, own_b, 6, work_order=wo_b, fg_completed_qty=0
    )
    frappe.db.set_value("Batch", code, "expiry_date", add_days(nowdate(), -1))
    close_work_order(wo_b, "Closed")

    def expired_return():
        se = make_stock_return_entry(wo_b)
        for r in se.items:
            r.use_serial_batch_fields = 1
            r.batch_no = code
            r.serial_and_batch_bundle = None
        se.insert()
        se.submit()
        return {"rows": rows(se), "order": wo_state(wo_b)}

    attempt(f"closed: the order's return of expired {code} 6", expired_return)
    attempt(
        f"closed: plain transfer of expired {code} 6 back to stores naming the order",
        lambda: {
            "rows": rows(stock_entry("Material Transfer", own_b, STORES, 6, work_order=wo_b)),
            "left_in_wip": wip("RM-B", own_b),
        },
    )
    frappe.db.commit()


def valuation():
    """The finished good's value after measured raw-material rows (option A), and where a
    consumption entry's cost goes. Raw materials at distinct rates in a WIP only one order uses."""
    from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

    group = "Products" if frappe.db.exists("Item Group", "Products") else "All Item Groups"
    for code, uom, rate in (("RM-V1", "Kg", 7), ("RM-V2", "Kg", 13), ("FG-VAL", "Nos", 1)):
        if not frappe.db.exists("Item", code):
            frappe.get_doc(
                {
                    "doctype": "Item",
                    "item_code": code,
                    "item_name": code,
                    "item_group": group,
                    "is_stock_item": 1,
                    "include_item_in_manufacturing": 1,
                    "valuation_rate": rate,
                    "stock_uom": uom,
                }
            ).insert()
    if not default_bom("FG-VAL"):
        bom = frappe.get_doc(
            {
                "doctype": "BOM",
                "item": "FG-VAL",
                "company": COMPANY,
                "quantity": 1,
                "is_active": 1,
                "is_default": 1,
                "rm_cost_as_per": "Valuation Rate",
            }
        )
        bom.append("items", {"item_code": "RM-V1", "qty": 2, "uom": "Kg", "rate": 7})
        bom.append("items", {"item_code": "RM-V2", "qty": 1, "uom": "Kg", "rate": 13})
        bom.insert()
        bom.submit()
    mark = "adr0012 probe valuation receipt"
    if not frappe.db.exists("Stock Entry", {"remarks": mark, "docstatus": 1}):
        r = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "stock_entry_type": "Material Receipt",
                "company": COMPANY,
                "remarks": mark,
            }
        )
        for code, rate in (("RM-V1", 7), ("RM-V2", 13)):
            r.append(
                "items", {"item_code": code, "qty": 1000, "t_warehouse": STORES, "basic_rate": rate}
            )
        r.insert()
        r.submit()
    out(
        case="settings",
        valuation_method=frappe.db.get_single_value("Stock Settings", "valuation_method"),
        bom_cost_per_unit=frappe.db.get_value("BOM", default_bom("FG-VAL"), "total_cost"),
        perpetual_inventory=frappe.db.get_value("Company", COMPANY, "enable_perpetual_inventory"),
    )

    def gl(voucher):
        sums = {}
        for g in frappe.get_all(
            "GL Entry",
            filters={"voucher_type": "Stock Entry", "voucher_no": voucher, "is_cancelled": 0},
            fields=["account", "debit", "credit"],
        ):
            sums[g.account] = round(sums.get(g.account, 0) + flt(g.debit) - flt(g.credit), 6)
        return sums

    def valued(se):
        fg = [r for r in se.items if r.is_finished_item]
        sle = frappe.get_all(
            "Stock Ledger Entry",
            filters={"voucher_no": se.name, "item_code": "FG-VAL", "is_cancelled": 0},
            fields=["incoming_rate", "stock_value_difference", "actual_qty"],
        )
        return {
            "rm": [
                {"item": r.item_code, "qty": r.qty, "rate": r.basic_rate, "amount": r.amount}
                for r in se.items
                if not r.is_finished_item
            ],
            "fg": [{"qty": r.qty, "basic_rate": r.basic_rate, "amount": r.amount} for r in fg],
            "outgoing": se.total_outgoing_value,
            "incoming": se.total_incoming_value,
            "value_difference": se.value_difference,
            "fg_sle": sle,
            "gl": gl(se.name),
        }

    def explicit(wo, purpose, qty, lines, loss=None):
        """The order's own maker, then its raw-material rows replaced by explicit rows."""
        se = frappe.get_doc(make_stock_entry(wo, purpose, qty))
        if loss:
            se.process_loss_qty = loss
            se.process_loss_percentage = None
            se.get_items()
        wip_wh = frappe.db.get_value("Work Order", wo, "wip_warehouse")
        for r in [r for r in se.items if not r.is_finished_item]:
            se.remove(r)
        for code, q in lines:
            se.append("items", {"item_code": code, "qty": q, "s_warehouse": wip_wh})
        se.items.sort(key=lambda r: int(r.is_finished_item or 0))
        for i, r in enumerate(se.items, 1):
            r.idx = i
        se.insert()
        se.submit()
        return se

    for basis in BASES:
        set_mfg(
            backflush_raw_materials_based_on=basis,
            validate_components_quantities_per_bom=0,
            material_consumption=0,
            get_rm_cost_from_consumption_entry=0,
        )
        tag = f"[{basis}]"
        wo = make_wo("FG-VAL", 15, wip_warehouse=new_wip())
        free_transfer(wo, [("RM-V1", 30), ("RM-V2", 15)])
        attempt(
            f"{tag} manufacture 5, RM-V1 measured 12 (BOM 10), RM-V2 5: rate 29.8 if measured,"
            " 27 if BOM",
            lambda: valued(explicit(wo, "Manufacture", 5, [("RM-V1", 12), ("RM-V2", 5)])),
        )
        attempt(
            f"{tag} manufacture 5, RM-V1 measured 7 (BOM 10), RM-V2 5: rate 22.8 if measured",
            lambda: valued(explicit(wo, "Manufacture", 5, [("RM-V1", 7), ("RM-V2", 5)])),
        )
        attempt(
            f"{tag} manufacture 5 with loss 1, RM-V1 11, RM-V2 5: good 4 at 35.5 if measured,"
            " 33.75 if BOM",
            lambda: valued(explicit(wo, "Manufacture", 5, [("RM-V1", 11), ("RM-V2", 5)], loss=1)),
        )
        out(
            case=f"{tag} order and finished goods",
            order=wo_state(wo),
            fg_bin=frappe.db.get_value(
                "Bin",
                {"item_code": "FG-VAL", "warehouse": FG},
                ["actual_qty", "valuation_rate", "stock_value"],
                as_dict=True,
            ),
        )

        # A consumption entry after the order completed: where does its cost go?
        wo2 = make_wo("FG-VAL", 2, wip_warehouse=new_wip())
        free_transfer(wo2, [("RM-V1", 4), ("RM-V2", 2)])
        explicit(wo2, "Manufacture", 2, [("RM-V1", 3), ("RM-V2", 2)])
        fg_before = frappe.db.get_value(
            "Bin", {"item_code": "FG-VAL", "warehouse": FG}, ["actual_qty", "stock_value"]
        )
        attempt(
            f"{tag} consumption entry for 1 after Completed, RM-V1 measured 1",
            lambda: {
                "status_before": frappe.db.get_value("Work Order", wo2, "status"),
                **valued(explicit(wo2, "Material Consumption for Manufacture", 1, [("RM-V1", 1)])),
                "expense_accounts": sorted(
                    {
                        r.expense_account
                        for r in frappe.get_all(
                            "Stock Entry Detail",
                            filters={
                                "parent": frappe.db.get_value(
                                    "Stock Entry",
                                    {
                                        "work_order": wo2,
                                        "purpose": "Material Consumption for Manufacture",
                                        "docstatus": 1,
                                    },
                                    "name",
                                )
                            },
                            fields=["expense_account"],
                        )
                    }
                ),
                "fg_before": fg_before,
                "fg_after": frappe.db.get_value(
                    "Bin", {"item_code": "FG-VAL", "warehouse": FG}, ["actual_qty", "stock_value"]
                ),
                "order": wo_state(wo2),
            },
        )
    set_mfg(backflush_raw_materials_based_on="BOM")
    frappe.db.commit()


# ------------------------------------------------------------------------------------ rights

RIGHTS_ROLE = "Probe Material Poster"
RIGHTS_USER = "material-poster@example.invalid"
# The companion's Poster role as installed (setup/install.py POSTER_RIGHTS).
POSTER_RIGHTS = {
    "Work Order": ("read",),
    "BOM": ("read",),
    "Stock Entry": ("create", "write", "submit"),
    "Serial and Batch Bundle": ("create", "write", "submit"),
}


def side_warehouse(name):
    """A synthetic warehouse beside the stores, such as a return or quarantine location."""
    full = f"{name} - {ABBR}"
    if not frappe.db.exists("Warehouse", full):
        frappe.get_doc(
            {
                "doctype": "Warehouse",
                "warehouse_name": name,
                "company": COMPANY,
                "parent_warehouse": frappe.db.get_value("Warehouse", STORES, "parent_warehouse"),
            }
        ).insert()
    return full


def rights():
    """The rights each material posting needs, for a user with one role and no desk access.

    Each operation starts from a role with no rights; rights are added one at a time as each
    refusal names them, as ADR-0010's ``perms`` did for the Manufacture entry. Administrator
    prepares orders and stock and commits; every attempt by the user is rolled back. Then every
    operation runs once more with exactly the companion's Poster rights.
    """
    import frappe.permissions as fp
    from erpnext.manufacturing.doctype.work_order.work_order import (
        close_work_order,
        make_stock_entry,
        make_stock_return_entry,
    )
    from frappe.permissions import add_permission, update_permission_property
    from frappe.utils import add_days, nowdate

    if not frappe.db.exists("Role", RIGHTS_ROLE):
        frappe.get_doc({"doctype": "Role", "role_name": RIGHTS_ROLE, "desk_access": 0}).insert()
    if not frappe.db.exists("User", RIGHTS_USER):
        u = frappe.get_doc(
            {
                "doctype": "User",
                "email": RIGHTS_USER,
                "first_name": "Material",
                "send_welcome_email": 0,
                "user_type": "System User",
            }
        )
        u.append("roles", {"role": RIGHTS_ROLE})
        u.insert(ignore_permissions=True)
    returns_wh, quarantine_wh = side_warehouse("Returns probe"), side_warehouse("Quarantine probe")
    set_mfg(backflush_raw_materials_based_on="BOM", material_consumption=1)

    def batch_row(qty, batch, frm, to=None):
        return {
            "item_code": "RM-B",
            "qty": qty,
            "s_warehouse": frm,
            "t_warehouse": to,
            "use_serial_batch_fields": 1,
            "batch_no": batch,
        }

    def admin_entry(purpose, wo, items, **header):
        se = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "company": COMPANY,
                "stock_entry_type": purpose,
                "work_order": wo,
                **header,
                "items": items,
            }
        )
        se.insert()
        se.submit()
        return se

    # Administrator's preparation, committed before any attempt.
    wo_plain = make_wo("FG-PLAIN", 10, wip_warehouse=new_wip())
    wo_tr = make_wo("FG-B", 10, wip_warehouse=new_wip())
    wo_mfg = make_wo("FG-B", 10, wip_warehouse=new_wip())
    wip_mfg = frappe.db.get_value("Work Order", wo_mfg, "wip_warehouse")
    admin_entry(
        "Material Transfer for Manufacture",
        wo_mfg,
        [batch_row(20, "RMB-NEW", STORES, wip_mfg)],
        fg_completed_qty=0,
    )
    wo_ret = make_wo("FG-B", 10, wip_warehouse=new_wip())
    wip_ret = frappe.db.get_value("Work Order", wo_ret, "wip_warehouse")
    admin_entry(
        "Material Transfer for Manufacture",
        wo_ret,
        [batch_row(20, "RMB-NEW", STORES, wip_ret)],
        fg_completed_qty=0,
    )
    m = frappe.get_doc(make_stock_entry(wo_ret, "Manufacture", 6))
    for r in m.items:
        if r.item_code == "RM-B":
            r.update({"qty": 11, "use_serial_batch_fields": 1, "batch_no": "RMB-NEW"})
            r.serial_and_batch_bundle = None
    m.insert()
    m.submit()
    close_work_order(wo_ret, "Closed")
    wo_exp = make_wo("FG-B", 10, wip_warehouse=new_wip())
    wip_exp = frappe.db.get_value("Work Order", wo_exp, "wip_warehouse")
    code = f"RMB-RIGHTS-{frappe.db.count('Batch', {'batch_id': ['like', 'RMB-RIGHTS-%']}) + 1}"
    frappe.get_doc(
        {
            "doctype": "Batch",
            "batch_id": code,
            "item": "RM-B",
            "manufacturing_date": add_days(nowdate(), -20),
            "expiry_date": add_days(nowdate(), 10),
        }
    ).insert()
    admin_entry("Material Receipt", None, [{**batch_row(10, code, None, STORES), "basic_rate": 10}])
    admin_entry(
        "Material Transfer for Manufacture",
        wo_exp,
        [batch_row(6, code, STORES, wip_exp)],
        fg_completed_qty=0,
    )
    frappe.db.set_value("Batch", code, "expiry_date", add_days(nowdate(), -1))
    frappe.db.commit()

    def transfer_plain():
        target = frappe.db.get_value("Work Order", wo_plain, "wip_warehouse")
        se = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "company": COMPANY,
                "work_order": wo_plain,
                "stock_entry_type": "Material Transfer for Manufacture",
                "fg_completed_qty": 0,
                "items": [
                    {"item_code": c, "qty": q, "s_warehouse": STORES, "t_warehouse": target}
                    for c, q in (("RM-1", 9.5), ("RM-2", 4))
                ],
            }
        )
        se.insert()
        se.submit()
        return se

    def transfer_lot():
        target = frappe.db.get_value("Work Order", wo_tr, "wip_warehouse")
        se = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "company": COMPANY,
                "work_order": wo_tr,
                "stock_entry_type": "Material Transfer for Manufacture",
                "fg_completed_qty": 0,
                "items": [batch_row(5, "RMB-NEW", STORES, target)],
            }
        )
        se.insert()
        se.submit()
        return se

    def manufacture_measured():
        se = frappe.get_doc(make_stock_entry(wo_mfg, "Manufacture", 2))
        for r in se.items:
            if r.item_code == "RM-B":
                r.update({"qty": 4.2, "use_serial_batch_fields": 1, "batch_no": "RMB-NEW"})
                r.serial_and_batch_bundle = None
        se.insert()
        se.submit()
        return se

    def consumption_lot():
        se = frappe.get_doc(make_stock_entry(wo_mfg, "Material Consumption for Manufacture", 1))
        se.items = []
        se.append("items", batch_row(0.7, "RMB-NEW", wip_mfg))
        se.insert()
        se.submit()
        return se

    def order_return():
        se = make_stock_return_entry(wo_ret)
        for r in se.items:
            r.update(
                {
                    "qty": 3,
                    "t_warehouse": returns_wh,
                    "use_serial_batch_fields": 1,
                    "batch_no": "RMB-NEW",
                }
            )
            r.serial_and_batch_bundle = None
        se.insert()
        se.submit()
        return se

    def expired_to_quarantine():
        return admin_entry(
            "Material Transfer", wo_exp, [batch_row(6, code, wip_exp, quarantine_wh)]
        )

    operations = {
        "transfer, no lot": transfer_plain,
        "transfer, lot": transfer_lot,
        "manufacture, measured lot row": manufacture_measured,
        "consumption-only, lot": consumption_lot,
        "order return after Closed, lot": order_return,
        "expired lot to quarantine": expired_to_quarantine,
    }

    def recording(orig):
        def wrapped(doctype, ptype="read", *a, **k):
            name = doctype if isinstance(doctype, str) else getattr(doctype, "doctype", doctype)
            try:
                ok = orig(doctype, ptype, *a, **k)
            except frappe.PermissionError:
                frappe.local.probe_last = (name, ptype)
                raise
            if not ok:
                frappe.local.probe_last = (name, ptype)
            return ok

        return wrapped

    fp.has_permission = recording(fp.has_permission)
    frappe.has_permission = recording(frappe.has_permission)

    def reset_role():
        for name in frappe.get_all("Custom DocPerm", {"role": RIGHTS_ROLE}, pluck="name"):
            frappe.delete_doc("Custom DocPerm", name, ignore_permissions=True, force=True)
        frappe.clear_cache()
        frappe.db.commit()

    def grant(doctype, ptype):
        add_permission(doctype, RIGHTS_ROLE, 0)
        update_permission_property(doctype, RIGHTS_ROLE, 0, ptype, 1)
        frappe.clear_cache(doctype=doctype)
        frappe.db.commit()

    def as_user(fn):
        frappe.local.probe_last = None
        frappe.set_user(RIGHTS_USER)
        try:
            se = fn()
            return {"ok": se.name, "purpose": se.purpose, "is_return": se.is_return}
        except frappe.PermissionError as e:
            return {"denied": err(e), "missing": frappe.local.probe_last}
        except Exception as e:
            return {"error": err(e), "trace": traceback.format_exc()[-800:]}
        finally:
            frappe.set_user("Administrator")
            frappe.db.rollback()

    union = {}
    for label, fn in operations.items():
        reset_role()
        granted = []
        for i in range(16):
            res = as_user(fn)
            out(operation=label, attempt=i, result=res)
            if "ok" in res or not res.get("missing"):
                break
            grant(*res["missing"])
            granted.append(res["missing"])
        out(operation=label, minimal_rights=granted, posted="ok" in res)
        for doctype, ptype in granted:
            union.setdefault(doctype, set()).add(ptype)
    out(union_of_minimal_rights={k: sorted(v) for k, v in sorted(union.items())})
    reset_role()
    for doctype, ptypes in POSTER_RIGHTS.items():
        for ptype in ptypes:
            grant(doctype, ptype)
    for label, fn in operations.items():
        out(operation=label, with_poster_rights=as_user(fn))
    beyond = {k: sorted(v - set(POSTER_RIGHTS.get(k, ()))) for k, v in union.items()}
    out(minimal_beyond_poster_rights={k: v for k, v in beyond.items() if v})
    reset_role()
    set_mfg(material_consumption=0)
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
    "sweep": sweep,
    "leftovers": leftovers,
    "valuation": valuation,
    "rights": rights,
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
