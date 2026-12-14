"""ADR-0010 validation probe on a disposable Frappe/ERPNext v16.61.0 site.

Run from the bench's sites directory as the bench user (run.sh does this):
    ../env/bin/python <path>/probe.py <site> <command> [args]
Commands: setup; dates [auto]; backflush; perms; rollback <en02_merged|companion|frappe> [noread];
conc-setup, worker and state (used by conc.sh and scen.sh); isocheck.
Prints one JSON object per line. Synthetic data only; never run it against a real site: it
creates a company, items, a webhook and a role, and changes Stock and Manufacturing Settings. It
refuses to run unless the site's own ``site_config.json`` sets ``adr0010_probe_disposable``
(``bench --site <site> set-config -p adr0010_probe_disposable 1``), and refuses if the bench-wide
``common_site_config.json`` sets it. Every command but ``setup`` refuses unless the probe's own
company exists.
`setup` needs PROBE_COUNTRY, PROBE_TIME_ZONE and PROBE_CURRENCY (any values ERPNext's setup
wizard accepts, such as a country name, an IANA time zone and a currency code).
"""

import hashlib
import json
import os
import sys
import time
import traceback

import frappe
from frappe.utils import add_days, flt, getdate, now_datetime, nowdate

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


FLAG = "adr0010_probe_disposable"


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


def make_wo(item, qty, skip_transfer=1, plan=None, plan_item=None):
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
            "production_plan": plan,
            "production_plan_item": plan_item,
        }
    )
    wo.insert()
    wo.submit()
    return wo.name


def stock_entry(wo, purpose, qty, batch=None, loss=None):
    from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

    se = frappe.get_doc(make_stock_entry(wo, purpose, qty))
    if loss is not None:
        se.process_loss_qty = loss
    for row in se.items:
        if row.is_finished_item and batch:
            row.batch_no = batch
            row.use_serial_batch_fields = 1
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
            "batch": r.batch_no,
        }
        for r in se.items
    ]


def make_batch(code, item, wo=None, mfg_date=None):
    b = frappe.get_doc(
        {
            "doctype": "Batch",
            "batch_id": code,
            "item": item,
            "reference_doctype": "Work Order" if wo else None,
            "reference_name": wo,
            "manufacturing_date": mfg_date,
        }
    )
    b.insert(ignore_permissions=True)
    return b


# ------------------------------------------------------------------------------------ setup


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
        for code in ("RM-1", "RM-2"):
            se.append(
                "items", {"item_code": code, "qty": 10000, "t_warehouse": STORES, "basic_rate": 10}
            )
        se.insert()
        se.submit()
    set_mfg(
        overproduction_percentage_for_work_order=10,
        backflush_raw_materials_based_on="BOM",
        make_serial_no_batch_from_work_order=0,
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


# ------------------------------------------------------------------------------------ dates


def dates():
    today = getdate(nowdate())
    if ARGS and ARGS[0] == "auto":
        wo2 = make_wo("FG-AUTO", 10)
        se = stock_entry(wo2, "Manufacture", 2)
        info = frappe.get_all(
            "Batch",
            {"item": "FG-AUTO"},
            ["name", "manufacturing_date", "expiry_date", "reference_doctype", "reference_name"],
        )
        out(
            case="ERP-created batch (create_new_batch)",
            entry=se.name,
            posting_date=se.posting_date,
            batch=info,
        )
        frappe.db.commit()
        return
    out(server_now=now_datetime(), nowdate=today, utc=__import__("datetime").datetime.utcnow())
    wo = make_wo("FG-BATCH", 50)
    b1 = make_batch("DT-REF-WO", "FG-BATCH", wo=wo)
    out(
        case="batch referencing the order, no date given",
        mfg=b1.manufacturing_date,
        expiry=b1.expiry_date,
    )
    b2 = make_batch("DT-MINUS3", "FG-BATCH", wo=wo, mfg_date=add_days(today, -3))
    out(
        case="manufacturing date supplied 3 days back",
        mfg=b2.manufacturing_date,
        expiry=b2.expiry_date,
    )
    b3 = make_batch("DT-MINUS12", "FG-BATCH", wo=wo, mfg_date=add_days(today, -12))
    out(
        case="manufacturing date 12 days back (expired)",
        mfg=b3.manufacturing_date,
        expiry=b3.expiry_date,
    )
    for code in ("DT-REF-WO", "DT-MINUS3", "DT-MINUS12"):
        frappe.db.savepoint("post")
        try:
            se = stock_entry(wo, "Manufacture", 2, batch=code)
            after = frappe.db.get_value(
                "Batch", code, ["manufacturing_date", "expiry_date"], as_dict=True
            )
            out(
                case=f"post with {code}",
                result="posted",
                entry=se.name,
                posting_date=se.posting_date,
                posting_time=se.posting_time,
                batch_after=after,
            )
        except Exception as e:
            frappe.db.rollback(save_point="post")
            out(case=f"post with {code}", result="refused", error=err(e))
    # ERP-created batch (route 1): the batch references the Stock Entry
    wo2 = make_wo("FG-AUTO", 10)
    se = stock_entry(wo2, "Manufacture", 2)
    info = frappe.get_all(
        "Batch",
        {"item": "FG-AUTO"},
        ["name", "manufacturing_date", "expiry_date", "reference_doctype", "reference_name"],
    )
    out(
        case="ERP-created batch (create_new_batch)",
        entry=se.name,
        posting_date=se.posting_date,
        batch=info,
    )
    frappe.db.commit()


# ------------------------------------------------------------------------------------ backflush


def consumed(se):
    return {r.item_code: r.qty for r in se.items if not r.is_finished_item and r.s_warehouse}


def wip_qty(item):
    return flt(frappe.db.get_value("Bin", {"item_code": item, "warehouse": WIP}, "actual_qty"))


def backflush():
    results = []
    for basis in ("BOM", "Material Transferred for Manufacture"):
        set_mfg(backflush_raw_materials_based_on=basis)
        for skip in (1, 0):
            wo = make_wo("FG-PLAIN", 10, skip_transfer=skip)
            if not skip:
                t = stock_entry(wo, "Material Transfer for Manufacture", 10)
                transferred = consumed(t) or {r.item_code: r.qty for r in t.items}
            else:
                transferred = None
            steps = []
            for qty in (6, 5):
                frappe.db.savepoint("bf")
                try:
                    se = stock_entry(wo, "Manufacture", qty)
                    steps.append({"output": qty, "consumed": consumed(se), "entry": se.name})
                except Exception as e:
                    frappe.db.rollback(save_point="bf")
                    steps.append({"output": qty, "refused": err(e)})
            produced = frappe.db.get_value("Work Order", wo, "produced_qty")
            row = {
                "basis": basis,
                "skip_transfer": skip,
                "work_order": wo,
                "transferred": transferred,
                "steps": steps,
                "produced_qty": produced,
            }
            out(backflush=row)
            results.append(row)
    set_mfg(backflush_raw_materials_based_on="BOM")
    frappe.db.commit()


# ------------------------------------------------------------------------------------ perms

ROLE = "Probe Output Poster"
USER = "poster@example.invalid"


def perms():
    from frappe.permissions import add_permission, update_permission_property

    if not frappe.db.exists("Role", ROLE):
        frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 0}).insert()
    if not frappe.db.exists("User", USER):
        u = frappe.get_doc(
            {
                "doctype": "User",
                "email": USER,
                "first_name": "Poster",
                "send_welcome_email": 0,
                "user_type": "System User",
            }
        )
        u.append("roles", {"role": ROLE})
        u.insert(ignore_permissions=True)
    wo = make_wo("FG-BATCH", 50)
    frappe.db.commit()

    granted = []

    def grant(doctype, ptype):
        add_permission(doctype, ROLE, 0)
        update_permission_property(doctype, ROLE, 0, ptype, 1)
        frappe.clear_cache(doctype=doctype)
        granted.append((doctype, ptype))

    def attempt(batch_code):
        frappe.set_user(USER)
        try:
            make_batch(batch_code, "FG-BATCH", wo=wo)  # permission bypassed for this insert only
            se = stock_entry(wo, "Manufacture", 1, batch=batch_code)
            return {"ok": se.name}
        except frappe.PermissionError as e:
            return {"denied": err(e), "missing": getattr(frappe.local, "probe_last", None)}
        except Exception as e:
            return {"error": err(e), "trace": traceback.format_exc()[-600:]}
        finally:
            frappe.set_user("Administrator")

    # Record what frappe.has_permission refuses, to name the missing right.
    import frappe.permissions as fp

    def wrap(orig):
        def recording(doctype, ptype="read", *a, **k):
            try:
                ok = orig(doctype, ptype, *a, **k)
            except frappe.PermissionError:
                frappe.local.probe_last = (
                    doctype if isinstance(doctype, str) else str(doctype),
                    ptype,
                )
                raise
            if not ok:
                frappe.local.probe_last = (
                    doctype if isinstance(doctype, str) else str(doctype),
                    ptype,
                )
            return ok

        return recording

    fp.has_permission = wrap(fp.has_permission)
    frappe.has_permission = wrap(frappe.has_permission)
    for i in range(12):
        frappe.local.probe_last = None
        res = attempt(f"PERM-{i:02d}")
        out(attempt=i, result=res)
        if "ok" in res:
            break
        frappe.db.rollback()
        missing = res.get("missing")
        if not missing:
            break
        grant(*missing)
        frappe.db.commit()
    out(minimal_rights_granted=granted)
    frappe.db.rollback()
    # Batch insert without the bypass
    frappe.set_user(USER)
    try:
        make_batch_doc = frappe.get_doc(
            {"doctype": "Batch", "batch_id": "PERM-NOBYPASS", "item": "FG-BATCH"}
        )
        make_batch_doc.insert()
        out(batch_insert_as_poster="allowed")
    except frappe.PermissionError as e:
        out(batch_insert_as_poster="refused", error=err(e))
    frappe.set_user("Administrator")
    frappe.db.rollback()
    # Per-DocType rights do not restrict the purpose: a Material Receipt with the same rights
    frappe.set_user(USER)
    try:
        se = frappe.get_doc(
            {"doctype": "Stock Entry", "stock_entry_type": "Material Receipt", "company": COMPANY}
        )
        se.append("items", {"item_code": "RM-1", "qty": 5, "t_warehouse": STORES, "basic_rate": 10})
        se.insert()
        se.submit()
        out(material_receipt_as_poster="posted", entry=se.name)
    except Exception as e:
        out(material_receipt_as_poster="refused", error=err(e))
    frappe.set_user("Administrator")
    frappe.db.rollback()
    frappe.set_user(USER)
    try:
        name = frappe.db.get_value("Stock Entry", {"work_order": wo, "docstatus": 1}, "name")
        doc = frappe.get_doc("Stock Entry", name)
        doc.cancel()
        out(cancel_as_poster="cancelled")
    except Exception as e:
        out(cancel_as_poster="refused", error=err(e))
    frappe.set_user("Administrator")
    frappe.db.rollback()
    roles = frappe.get_roles(USER)
    out(poster_roles=roles)


# ------------------------------------------------------------------------------------ rollback


def redis_state(conn):
    state = {}
    for key in conn.scan_iter(count=1000):
        k = key.decode() if isinstance(key, bytes) else key
        try:
            raw = conn.dump(key) or b""
        except Exception:
            raw = b""
        state[k] = hashlib.sha1(raw).hexdigest()
    return state


def db_counts():
    tables = [
        "Stock Entry",
        "Stock Ledger Entry",
        "GL Entry",
        "Serial and Batch Bundle",
        "Batch",
        "Repost Item Valuation",
        "Error Log",
        "Version",
        "Comment",
        "Email Queue",
        "Notification Log",
        "Webhook Request Log",
        "Payment Ledger Entry",
        "Stock Reservation Entry",
    ]
    c = {t: frappe.db.count(t) for t in tables if frappe.db.table_exists(t)}
    c["series"] = dict(frappe.db.sql("select name, current from tabSeries"))
    return c


def callbacks():
    db = frappe.db
    return {
        n: [getattr(f, "__qualname__", repr(f)) for f in getattr(db, n)._functions]
        for n in ("before_commit", "after_commit", "before_rollback", "after_rollback")
    }


def files():
    base = frappe.get_site_path()
    found = []
    for sub in ("public/files", "private/files"):
        p = os.path.join(base, sub)
        if os.path.isdir(p):
            found += [os.path.join(sub, f) for f in os.listdir(p)]
    return sorted(found)


def rollback_probe():
    """A post rolled back to a savepoint, as EN-02 does on a durable rejection."""
    style = ARGS[0] if ARGS else "companion"
    if not frappe.db.exists("Webhook", {"webhook_doctype": "Stock Entry"}):
        frappe.get_doc(
            {
                "doctype": "Webhook",
                "name": "Probe Stock Entry submit",
                "webhook_doctype": "Stock Entry",
                "webhook_docevent": "on_submit",
                "request_url": "http://127.0.0.1:9/probe",
                "request_method": "POST",
                "request_structure": "Form URL-Encoded",
                "enabled": 1,
                "webhook_data": [{"fieldname": "name", "key": "name"}],
            }
        ).insert()
    wo = make_wo("FG-BATCH", 50)
    frappe.db.commit()
    cache = frappe.cache
    queue = frappe.get_attr("frappe.utils.background_jobs.get_redis_conn")()
    frappe.get_cached_doc("Work Order", wo)  # the committed order is in Redis's document cache
    wo_key = f"document_cache::Work Order::{wo}"
    before = {
        "db": db_counts(),
        "redis": redis_state(cache),
        "rq": redis_state(queue),
        "files": files(),
        "produced": frappe.db.get_value("Work Order", wo, "produced_qty"),
    }
    # EN-02: READ COMMITTED transaction, receipt claim, then the effect under a savepoint.
    frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
    frappe.db.rollback()  # as EN-02: the next transaction starts at READ COMMITTED
    marker = frappe.get_doc(
        {"doctype": "ToDo", "description": f"probe receipt stand-in {style}"}
    ).insert()
    frappe.db.savepoint("effect")
    from frappe.desk.form.linked_with import (
        capture_pending_side_effects,
        discard_side_effects_since,
    )

    from neuradix_manufacturing_erpnext.integration import commands

    en02_snapshot = {
        n: len(getattr(frappe.db, n)._functions)
        for n in ("before_commit", "after_commit", "before_rollback", "after_rollback")
    }
    en02_realtime = (
        list(getattr(frappe.local, "_realtime_log", []) or [])
        if hasattr(frappe.local, "_realtime_log")
        else None
    )
    frappe_snapshot = capture_pending_side_effects()
    companion_snapshot = commands.queued_work()
    make_batch("RB-001", "FG-BATCH", wo=wo)
    se = stock_entry(wo, "Manufacture", 5, batch="RB-001")
    redis_after_post = sorted(
        k for k, v in redis_state(cache).items() if before["redis"].get(k) != v
    )
    order_cached_after_post = (cache.get_value(wo_key) or frappe._dict()).get("produced_qty")
    explicit_read = not (len(ARGS) > 1 and ARGS[1] == "noread")
    # Anything in the same request reading the order through the cache caches uncommitted data.
    cached_during = frappe.get_cached_doc("Work Order", wo).produced_qty if explicit_read else None
    during = {
        "entry": se.name,
        "callbacks": callbacks(),
        "webhook_queue": len(getattr(frappe.local, "_webhook_queue", None) or []),
        "realtime": len(getattr(frappe.local, "_realtime_log", None) or []),
        "redis_changed": sorted(
            k for k, v in redis_state(cache).items() if before["redis"].get(k) != v
        ),
        "rq_changed": sorted(k for k, v in redis_state(queue).items() if before["rq"].get(k) != v),
        "files_new": sorted(set(files()) - set(before["files"])),
        "cached_order_produced_qty": cached_during,
        "explicit_cached_read": explicit_read,
        "redis_changed_by_post_alone": redis_after_post,
        "order_cache_after_post_alone": order_cached_after_post,
    }
    frappe.db.rollback(save_point="effect")
    if style == "en02_merged":  # the helper as merged with EN-02 (companion PR #5)
        for n, size in en02_snapshot.items():
            fns = getattr(frappe.db, n)._functions
            while len(fns) > size:
                fns.pop()
        if en02_realtime is None:
            if hasattr(frappe.local, "_realtime_log"):
                del frappe.local._realtime_log
        else:
            frappe.local._realtime_log = en02_realtime
    elif style == "frappe":
        discard_side_effects_since(frappe_snapshot)
    elif style == "companion":  # the companion's helper as checked out on this bench
        commands.discard_work_since(companion_snapshot)
    after_rb = {
        "callbacks": callbacks(),
        "webhook_queue": len(getattr(frappe.local, "_webhook_queue", None) or []),
        "redis_order_cached": cache.get_value(wo_key) is not None,
        "cached_order_produced_qty": (cache.get_value(wo_key) or frappe._dict()).get(
            "produced_qty"
        ),
    }
    frappe.db.commit()  # the rejection receipt commits
    time.sleep(1)
    after = {
        "db": db_counts(),
        "files": files(),
        "rq_changed": sorted(k for k, v in redis_state(queue).items() if before["rq"].get(k) != v),
        "redis_changed": sorted(
            k for k, v in redis_state(cache).items() if before["redis"].get(k) != v
        ),
        "redis_order_cached": cache.get_value(wo_key) is not None,
        "cached_order_produced_qty": (cache.get_value(wo_key) or frappe._dict()).get(
            "produced_qty"
        ),
        "db_produced_qty": frappe.db.get_value("Work Order", wo, "produced_qty"),
        "entry_exists": bool(frappe.db.exists("Stock Entry", se.name)),
        "batch_exists": bool(frappe.db.exists("Batch", "RB-001")),
    }
    db_diff = {
        k: (before["db"][k], after["db"][k])
        for k in before["db"]
        if before["db"][k] != after["db"][k]
    }
    out(
        style=style,
        before_produced=before["produced"],
        during=during,
        after_savepoint_rollback=after_rb,
        after_commit=after,
        db_differences=db_diff,
        marker=marker.name,
    )
    # Clean the marker and leave the cache consistent for the next run.
    frappe.delete_doc("ToDo", marker.name, ignore_permissions=True)
    frappe.clear_document_cache("Work Order", wo)
    frappe.db.commit()


# ------------------------------------------------------------------------------------ concurrency


def conc_setup():
    """Two orders on one Production Plan row, two on different rows, one plain order."""
    set_mfg(overproduction_percentage_for_work_order=10)
    # The lock row a companion would own (own_first mode); DDL commits implicitly.
    frappe.db.sql_ddl(
        "create table if not exists probe_posting_lock "
        "(k varchar(140) primary key, n int not null) engine=InnoDB"
    )
    plan = frappe.get_doc(
        {
            "doctype": "Production Plan",
            "company": COMPANY,
            "get_items_from": "",
            "posting_date": nowdate(),
        }
    )
    for item in ("FG-PLAIN", "FG-PLAIN2"):
        plan.append(
            "po_items",
            {
                "item_code": item,
                "bom_no": default_bom(item),
                "planned_qty": 10,
                "warehouse": FG,
                "planned_start_date": now_datetime(),
                "stock_uom": "Nos",
            },
        )
    plan.insert()
    plan.submit()
    r1, r2 = plan.po_items[0].name, plan.po_items[1].name
    same_a = make_wo("FG-PLAIN", 6, plan=plan.name, plan_item=r1)
    same_b = make_wo("FG-PLAIN", 4, plan=plan.name, plan_item=r1)
    diff_c = make_wo("FG-PLAIN2", 10, plan=plan.name, plan_item=r2)
    frappe.db.commit()
    names = {
        "plan": plan.name,
        "row1": r1,
        "row2": r2,
        "same_a": same_a,
        "same_b": same_b,
        "diff_c": diff_c,
    }
    for key in ("solo_1", "solo_2", "solo_3", "solo_4", "solo_5", "solo_6"):
        names[key] = make_wo("FG-PLAIN", 10)
    frappe.db.commit()
    out(conc_setup=names)


def wait_for(path, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if os.path.exists(path):
            return True
        time.sleep(0.05)
    return False


def worker():
    wo, qty, mode, isolation, me, other, tag = ARGS
    qty = flt(qty)
    t0 = time.time()
    res = {"tag": tag, "wo": wo, "qty": qty, "mode": mode, "isolation": isolation}
    try:
        # As EN-02: set the session level, then end the open transaction so the next one uses it.
        level = "READ COMMITTED" if isolation == "rc" else "REPEATABLE READ"
        frappe.db.sql(f"SET SESSION TRANSACTION ISOLATION LEVEL {level}")
        frappe.db.sql("SET SESSION innodb_lock_wait_timeout = 15")
        frappe.db.rollback()
        frappe.db.sql("select 1")  # opens the transaction (its snapshot under REPEATABLE READ)
        # Proof of the running transaction's level: a READ COMMITTED read sees other commits.
        res["session_level"] = frappe.db.sql("select @@session.transaction_isolation")[0][0]
        frappe.db.sql("select produced_qty from `tabWork Order` where name=%s", wo)
        if mode == "plan_first":
            plan, item = frappe.db.get_value(
                "Work Order", wo, ["production_plan", "production_plan_item"]
            )
            if plan:
                frappe.db.sql(
                    "select name from `tabProduction Plan Item` where name=%s for update", item
                )
        if mode in ("wo_first", "plan_first"):
            frappe.db.sql("select name from `tabWork Order` where name=%s for update", wo)
        if mode == "own_first":
            # A lock row the companion owns, keyed by the order's plan (or the order): no ERP row.
            plan = frappe.db.get_value("Work Order", wo, "production_plan")
            frappe.db.sql(
                "insert into probe_posting_lock (k, n) values (%s, 1) "
                "on duplicate key update n = n + 1",
                plan or wo,
            )
        res["locked_at"] = round(time.time() - t0, 2)
        open(me, "w").close()
        res["saw_other"] = wait_for(other, 4)
        se = stock_entry(wo, "Manufacture", qty)
        # Read after the ERP's own locks are held: the order's quantity including this entry.
        res["produced_in_tx"] = frappe.db.sql(
            "select produced_qty from `tabWork Order` where name=%s", wo
        )[0][0]
        frappe.db.commit()
        res.update(result="posted", entry=se.name)
    except Exception as e:
        try:
            frappe.db.rollback()
        except Exception:
            pass
        res.update(result="failed", error=err(e))
        if not os.path.exists(me):
            open(me, "w").close()
    res["seconds"] = round(time.time() - t0, 2)
    res["produced_after"] = frappe.db.get_value("Work Order", wo, "produced_qty")
    out(worker=res)


def other_connection_increment():
    """Commit a change from a second connection (the site's own credentials)."""
    import pymysql

    conf = frappe.conf
    other = pymysql.connect(
        host=conf.db_host or "127.0.0.1",
        port=int(conf.db_port or 3306),
        user=conf.get("db_user") or conf.db_name,
        password=conf.db_password,
        database=conf.db_name,
        autocommit=True,
    )
    try:
        with other.cursor() as cursor:
            cursor.execute("update probe_iso set v = v + 1 where id = 1")
    finally:
        other.close()


def isocheck():
    """Which level a transaction runs at, depending on when SET SESSION is issued."""
    frappe.db.sql_ddl(
        "create table if not exists probe_iso (id int primary key, v int) engine=InnoDB"
    )
    frappe.db.sql("insert ignore into probe_iso values (1, 0)")
    frappe.db.commit()
    for order in ("set_then_rollback", "rollback_then_set"):
        frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        frappe.db.rollback()
        if order == "set_then_rollback":
            frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
            frappe.db.rollback()
        else:
            frappe.db.rollback()
            frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
        first = frappe.db.sql("select v from probe_iso where id=1")[0][0]
        other_connection_increment()
        second = frappe.db.sql("select v from probe_iso where id=1")[0][0]
        out(
            isocheck=order,
            first=first,
            second=second,
            behaves_as="READ COMMITTED" if second != first else "REPEATABLE READ (snapshot)",
        )
        frappe.db.rollback()


def state():
    names = json.loads(ARGS[0])
    res = {}
    for k, v in names.items():
        if frappe.db.exists("Work Order", v):
            submitted = frappe.db.sql(
                "select coalesce(sum(fg_completed_qty), 0) from `tabStock Entry` "
                "where work_order=%s and purpose='Manufacture' and docstatus=1",
                v,
            )[0][0]
            res[k] = {
                "produced_qty": frappe.db.get_value("Work Order", v, "produced_qty"),
                "sum_of_entries": submitted,
                "planned": frappe.db.get_value("Work Order", v, "qty"),
            }
    if "row1" in names:
        res["plan_rows"] = frappe.get_all(
            "Production Plan Item",
            {"parent": names["plan"]},
            ["name", "planned_qty", "produced_qty"],
        )
    out(state=res)


if __name__ == "__main__":
    connect()
    try:
        require_disposable_site()
        {
            "setup": setup,
            "dates": dates,
            "backflush": backflush,
            "perms": perms,
            "rollback": rollback_probe,
            "conc-setup": conc_setup,
            "isocheck": isocheck,
            "worker": worker,
            "state": state,
        }[CMD]()
    except Exception as e:
        out(fatal=err(e), trace=traceback.format_exc()[-1500:])
        frappe.db.rollback()
    finally:
        frappe.destroy()
